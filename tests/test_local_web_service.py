from __future__ import annotations

import importlib.util
import base64
import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock, patch

import pytest

from game_pipeline.gameplay_contracts import (
    requested_collectible_count,
    requested_play_minutes,
    requested_zone_count,
)
from mainflow.ArtifactManager import ArtifactManager
from mainflow.contracts import LogicAnalysis, MAX_APPROVED_FEATURES, ParsedRequest, WorkflowState
from mainflow.nodes import analysis_node, logic_analysis_node, parse_input_node, user_input_node
from mainflow.nodes.logic_analysis import _load_approved_logic_analysis
from mainflow.preview_features import main as preview_main

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
LOCAL_WEB_ROOT = REPOSITORY_ROOT / "CI" / "CD" / "LocalWeb"


def _load_service_module():
    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_service",
        LOCAL_WEB_ROOT / "service.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _request_payload() -> dict[str, str]:
    return {
        "image_style": "Pixel Art",
        "mood_style": "Fantasy",
        "genre": "플랫포머",
        "viewpoint": "사이드뷰",
        "condition": "플레이어가 좌우로 이동하고 점프한 뒤 목적지에 도달한다.",
    }


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
def test_terminal_processing_time_is_frozen_and_restored(tmp_path, status):
    service = _load_service_module()
    root = tmp_path / ("a" * 32)
    root.mkdir()
    (root / "request.json").write_text("{}")
    job = service.WorkflowJob(
        root.name, "generate", root / "request.json", root, status=status, progress_started_at=100
    )
    with patch.object(service.time, "monotonic", return_value=150):
        job.persist_state()
    with patch.object(service.time, "monotonic", return_value=900):
        assert job.processing_seconds() == 50
        with patch.object(service, "JOB_ROOT", tmp_path):
            restored = service.WorkflowJobManager(Mock()).get(job.job_id)
    with patch.object(service.time, "monotonic", return_value=1500):
        assert restored.processing_seconds() == 50


def test_cancelled_worker_cannot_fail_new_revision(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "race",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        status="completed",
        game_builder="codex_cli",
        revision_status="running",
        active_revision_id="old",
    )
    manager.jobs[job.job_id] = job

    def delayed_failure(*args):
        manager.cancel(job.job_id)
        with (
            patch.object(manager, "_unity_project_root", return_value=tmp_path),
            patch.object(service.threading, "Thread"),
        ):
            manager.revise(job.job_id, "new request")
        raise RuntimeError("old process exited")

    with patch.object(manager, "_run_revision_body", side_effect=delayed_failure):
        manager._run_revision(job, tmp_path, "old")
    assert job.revision_status == "running"
    assert job.active_revision_id != "old"
    assert job.revision_messages[-1]["content"] == "new request"
    assert not any("old process exited" in line for line in job.logs)


def test_stale_stream_does_not_clear_new_process_or_write_logs(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "stream",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        revision_status="running",
        active_revision_id="old",
    )
    newer_process = Mock()
    old_process = Mock()

    def old_output():
        job.active_revision_id = "new"
        job.process = newer_process
        yield "stale output"

    old_process.stdout = old_output()
    old_process.wait.return_value = 1
    with patch.object(service.subprocess, "Popen", return_value=old_process):
        manager._stream_process(job, ["agent"], {"ENV": "test"}, revision_id="old")
    assert job.process is newer_process
    assert job.logs == []


@pytest.mark.parametrize("validation_status", [None, "failed", "passed"])
def test_revision_completion_requires_host_validation_result(tmp_path, validation_status):
    service = _load_service_module()
    settings = Mock()
    settings.process_environment.return_value = {}
    manager = service.WorkflowJobManager(settings)
    request_file = tmp_path / "request.json"
    request_file.write_text("{}")
    job = service.WorkflowJob(
        "verified",
        "generate",
        request_file,
        tmp_path,
        game_builder="codex_cli",
        status="completed",
        revision_status="running",
        active_revision_id="current",
    )

    def run_worker(job, command, environment, **kwargs):
        audit = Path(command[-1]).parent
        (audit / "revision_result.json").write_text(
            json.dumps(
                {
                    "status": "completed",
                    "summary": "agent completed",
                    "validation_status": validation_status,
                }
            )
        )
        return 0

    with patch.object(manager, "_stream_process", side_effect=run_worker):
        manager._run_revision(job, tmp_path, "current")
    assert job.revision_status == ("completed" if validation_status == "passed" else "failed")


def test_completed_imported_revision_queues_host_publication(tmp_path, monkeypatch):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    state_root = workspace / ".localweb"
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(service, "LOCAL_WEB_STATE_ROOT", state_root)
    project_id = "20261129_01"
    project = workspace / project_id / "game" / "unity_project"
    (project / "ProjectSettings").mkdir(parents=True)
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    marker = state_root / "imported_sources" / f"{project_id}.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("{}")
    request_file = tmp_path / "request.json"
    request_file.write_text("{}")
    job = service.WorkflowJob(
        "a" * 32,
        "generate",
        request_file,
        tmp_path,
        game_builder="codex_cli",
        status="completed",
        revision_status="running",
        active_revision_id="current",
        project_id=project_id,
    )
    manager = service.WorkflowJobManager(Mock())
    manager.settings.process_environment.return_value = {}

    def run_worker(_job, command, _environment, **_kwargs):
        audit = Path(command[-1]).parent
        (audit / "revision_result.json").write_text(
            json.dumps({"status": "completed", "summary": "done", "validation_status": "passed"})
        )
        return 0

    with patch.object(manager, "_stream_process", side_effect=run_worker):
        manager._run_revision(job, project, "current")
    pending = marker.with_name(f"{project_id}.publish.json")
    assert job.revision_status == "completed"
    assert json.loads(pending.read_text())["version"] == f"{job.job_id}:1"
    assert job.snapshot()["source_sync_status"] == "unverified"
    pending.with_suffix(".error.json").write_text('{"error":"Unity Editor save conflict"}')
    assert job.snapshot()["source_sync_status"] == "unverified"
    pending.unlink()
    assert job.snapshot()["source_sync_status"] == "unverified"


def test_revision_rejects_unfinished_or_duplicate_requests(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "chat-test", "generate", tmp_path / "request.json", tmp_path, game_builder="codex_cli"
    )
    manager.jobs[job.job_id] = job
    with pytest.raises(ValueError, match="생성"):
        manager.revise(job.job_id, "점프 높이를 늘려줘")
    job.status = "completed"
    job.revision_status = "running"
    with pytest.raises(ValueError, match="이전"):
        manager.revise(job.job_id, "점프 높이를 늘려줘")
    with pytest.raises(ValueError, match="수정"):
        manager.build_webgl(job.job_id)


def test_output_directory_rejects_nonempty_folder(tmp_path):
    service = _load_service_module()
    (tmp_path / "keep.txt").write_text("preserve", encoding="utf-8")
    request = service.GenerationRequest(
        mode="generate", output_directory=str(tmp_path), **_request_payload()
    )
    manager = service.WorkflowJobManager(Mock())
    with pytest.raises(ValueError, match="비어"):
        manager.create(request)
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "preserve"


def test_folder_browser_lists_only_visible_directories(tmp_path):
    service = _load_service_module()
    (tmp_path / "나의 게임").mkdir()
    (tmp_path / ".private").mkdir()
    (tmp_path / "file.txt").write_text("not a directory", encoding="utf-8")
    result = service.browse_project_directories(str(tmp_path))
    assert result["path"] == str(tmp_path.resolve())
    assert result["directories"] == [
        {"name": "나의 게임", "path": str((tmp_path / "나의 게임").resolve())}
    ]
    with pytest.raises(ValueError):
        service.browse_project_directories(str(tmp_path / "missing"))


def test_import_project_copies_unity_source_and_conversation(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_import", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "external"
    (source / "ProjectSettings").mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.2.8f1")
    (source / "Assets").mkdir()
    (source / "Packages").mkdir()
    (source / "Assets" / "Game.cs").write_text("class Game {}")
    (source / "Library").mkdir()
    (source / "Library" / "cache").write_text("ignore")
    (source / ".mainflow").mkdir()
    (source / ".mainflow" / "conversation.json").write_text('{"name":"기존 게임"}')
    (source / ".mainflow" / "workflow.log").write_text("original log\n")
    (source / ".mainflow" / "attachments").mkdir()
    (source / ".mainflow" / "attachments" / "reference.png").write_bytes(b"reference")
    imported_id = bridge.import_project_folder(source, workspace)
    target = workspace / imported_id / "game" / "unity_project"
    assert (target / "Assets" / "Game.cs").is_file()
    assert not (target / "Library").exists()
    assert (
        json.loads((target / ".mainflow" / "conversation.json").read_text())["name"] == "기존 게임"
    )
    assert "original log" in (target / ".mainflow" / "workflow.log").read_text()
    assert (target / ".mainflow" / "attachments" / "reference.png").read_bytes() == b"reference"
    assert bridge.import_project_folder(target, workspace) == imported_id
    assert bridge.import_project_folder(source, workspace) == imported_id
    assert bridge.imported_source(imported_id, workspace) == source
    (target / "Assets" / "Game.cs").write_text("class Updated {}")
    preview_support = target / "Assets" / "GameTemplate" / "Editor" / "WebGLPreviewBuilder.cs"
    preview_support.parent.mkdir(parents=True)
    preview_support.write_text("injected preview support")
    bridge.sync_imported_project(imported_id, "publish", workspace)
    assert (source / "Assets" / "Game.cs").read_text() == "class Updated {}"
    assert not (source / "Assets" / "GameTemplate" / "Editor" / "WebGLPreviewBuilder.cs").exists()
    (source / "Assets" / "Game.cs").write_text("class EditedInUnity {}")
    assert bridge.source_has_changes(imported_id, workspace)
    bridge.sync_imported_project(imported_id, "prepare", workspace)
    assert (target / "Assets" / "Game.cs").read_text() == "class EditedInUnity {}"
    assert not bridge.source_has_changes(imported_id, workspace)
    (source / "Assets" / "Game.cs").unlink()
    assert bridge.source_has_changes(imported_id, workspace)
    bridge.sync_imported_project(imported_id, "prepare", workspace)
    assert not (target / "Assets" / "Game.cs").exists()
    (target / "Assets" / "NewGame.cs").write_text("class NewGame {}")
    bridge.sync_imported_project(imported_id, "publish", workspace)
    assert (source / "Assets" / "NewGame.cs").exists()
    (target / "Assets" / "NewGame.cs").unlink()
    bridge.sync_imported_project(imported_id, "publish", workspace)
    assert not (source / "Assets" / "NewGame.cs").exists()
    assert list((source / ".mainflow" / "removed_assets").rglob("NewGame.cs"))
    (target / ".mainflow" / "conversation.json").write_text('{"name":"수정된 이름"}')
    bridge.sync_imported_project(imported_id, "metadata", workspace)
    assert (
        json.loads((source / ".mainflow" / "conversation.json").read_text())["name"]
        == "수정된 이름"
    )


def test_imported_project_publish_detects_source_conflict_and_keeps_pending(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_conflict", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    original = source / "Assets" / "Game.cs"
    original.write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs"
    copy.write_text("agent revision")
    original.write_text("Unity Editor edit")
    pending = workspace / ".localweb" / "imported_sources" / f"{project_id}.publish.json"
    pending.write_text('{"version":"revision:2"}')

    bridge.process_pending_publications(workspace)

    assert original.read_text() == "Unity Editor edit"
    assert pending.is_file()
    assert pending.with_suffix(".error.json").is_file()
    with pytest.raises(FileExistsError, match="Game.cs"):
        bridge.publish_imported_revision(project_id, "revision:2", workspace)


def test_import_mapping_cannot_be_redirected_from_shared_workspace(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_private_mapping", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "selected"
    victim = tmp_path / "victim"
    for project in (source, victim):
        for directory in ("Assets", "Packages", "ProjectSettings"):
            (project / directory).mkdir(parents=True)
        (project / "ProjectSettings" / "ProjectVersion.txt").write_text(
            "m_EditorVersion: 6000.0.71f1"
        )
        (project / "Assets" / "Game.cs").write_text(project.name)
    project_id = bridge.import_project_folder(source, workspace)
    public = bridge._import_marker(project_id, workspace)
    assert "source" not in json.loads(public.read_text())
    public.write_text(json.dumps({"source": str(victim), "source_hashes": {}}))
    copy = workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs"
    copy.write_text("agent edit")

    assert bridge.imported_source(project_id, workspace) == source
    bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "Game.cs").read_text() == "agent edit"
    assert (victim / "Assets" / "Game.cs").read_text() == "victim"


def test_import_publish_detects_edit_after_initial_conflict_check(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_race", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    original = source / "Assets" / "Game.cs"
    original.write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs"
    copy.write_text("agent revision")
    check = bridge._check_publish_conflicts

    def editor_saves_after_check(*args):
        result = check(*args)
        original.write_text("Unity Editor save")
        return result

    monkeypatch.setattr(bridge, "_check_publish_conflicts", editor_saves_after_check)
    with pytest.raises(FileExistsError, match="Game.cs"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert original.read_text() == "Unity Editor save"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows file sharing semantics")
def test_import_publish_exclusive_handle_blocks_concurrent_editor_write(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_file_lock", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    file = tmp_path / "Game.cs"
    file.write_text("before")
    with bridge._exclusive_existing_file(file):
        with pytest.raises(OSError):
            file.write_text("Editor save")
    assert file.read_text() == "before"


def test_import_publish_rolls_back_earlier_files_when_later_file_conflicts(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_rollback", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    for name in ("A.cs", "B.cs"):
        (source / "Assets" / name).write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    for name in ("A.cs", "B.cs"):
        (copy / name).write_text("agent edit")
    publish_file = bridge._publish_file

    def editor_saves_second_file(working, destination, baseline_hash):
        if destination.name == "B.cs":
            destination.write_text("Unity Editor save")
        return publish_file(working, destination, baseline_hash)

    monkeypatch.setattr(bridge, "_publish_file", editor_saves_second_file)
    with pytest.raises(FileExistsError, match="B.cs"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "A.cs").read_text() == "original"
    assert (source / "Assets" / "B.cs").read_text() == "Unity Editor save"


def test_import_publish_keeps_editor_write_when_it_matches_agent_result(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_matching_editor_write", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    for name in ("A.cs", "B.cs"):
        (source / "Assets" / name).write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    for name in ("A.cs", "B.cs"):
        (copy / name).write_text("agent edit")
    publish_file = bridge._publish_file

    def editor_writes_matching_result(working, destination, baseline_hash):
        if destination.name == "A.cs":
            destination.write_text("agent edit")
        elif destination.name == "B.cs":
            raise FileExistsError("later conflict")
        return publish_file(working, destination, baseline_hash)

    monkeypatch.setattr(bridge, "_publish_file", editor_writes_matching_result)
    with pytest.raises(FileExistsError, match="later conflict"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "A.cs").read_text() == "agent edit"
    assert (source / "Assets" / "B.cs").read_text() == "original"


def test_import_publish_restores_removed_file_on_later_conflict(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_removed_rollback", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Removed.cs").write_text("original")
    (source / "Assets" / "Changed.cs").write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "Removed.cs").unlink()
    (copy / "Changed.cs").write_text("agent edit")

    def reject_change(*_args):
        raise FileExistsError("Unity Editor save")

    monkeypatch.setattr(bridge, "_publish_file", reject_change)
    with pytest.raises(FileExistsError, match="Unity Editor save"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "Removed.cs").read_text() == "original"


def test_import_publish_preserves_editor_change_during_file_removal(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_remove_editor_change", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    removed_file = source / "Assets" / "Removed.cs"
    removed_file.write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    (workspace / project_id / "game" / "unity_project" / "Assets" / "Removed.cs").unlink()
    replace = Path.replace

    def editor_saves_before_removal(path, target):
        if path == removed_file:
            path.write_text("Editor save")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", editor_saves_before_removal)
    with pytest.raises(FileExistsError, match="Removed.cs"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert removed_file.read_text() == "Editor save"


def test_import_publish_removes_new_file_on_later_conflict(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_new_rollback", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "A.cs").write_text("new")
    (copy / "B.cs").write_text("new")
    publish_file = bridge._publish_file

    def reject_second(working, destination, baseline_hash):
        if destination.name == "B.cs":
            raise FileExistsError("Unity Editor save")
        return publish_file(working, destination, baseline_hash)

    monkeypatch.setattr(bridge, "_publish_file", reject_second)
    with pytest.raises(FileExistsError, match="Unity Editor save"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert not (source / "Assets" / "A.cs").exists()
    assert not (source / "Assets" / "B.cs").exists()


def test_import_publish_preserves_new_file_changed_by_editor_during_rollback(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_new_editor_change", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "A.cs").write_text("agent edit")
    (copy / "B.cs").write_text("agent edit")
    publish_file = bridge._publish_file

    def editor_changes_first_file(working, destination, baseline_hash):
        if destination.name == "B.cs":
            (source / "Assets" / "A.cs").write_text("Editor save")
            raise FileExistsError("later conflict")
        return publish_file(working, destination, baseline_hash)

    monkeypatch.setattr(bridge, "_publish_file", editor_changes_first_file)
    with pytest.raises(RuntimeError, match="복구 파일"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "A.cs").read_text() == "Editor save"


def test_import_publish_restores_metadata_when_private_receipt_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_metadata_rollback", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings", ".mainflow"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Game.cs").write_text("original")
    (source / ".mainflow" / "conversation.json").write_text("old metadata")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project"
    (copy / "Assets" / "Game.cs").write_text("agent edit")
    (copy / ".mainflow" / "conversation.json").write_text("new metadata")
    (copy / ".mainflow" / "new.json").write_text("new file")

    def receipt_fails(*_args):
        raise OSError("private receipt write failed")

    monkeypatch.setattr(bridge, "_write_mapping", receipt_fails)
    with pytest.raises(OSError, match="private receipt write failed"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "Game.cs").read_text() == "original"
    assert (source / ".mainflow" / "conversation.json").read_text() == "old metadata"
    assert not (source / ".mainflow" / "new.json").exists()


def test_import_publish_restores_deleted_file_when_archive_creation_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_archive_failure", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Removed.cs").write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "Removed.cs").unlink()
    mkdir = Path.mkdir

    def fail_archive_mkdir(path, *args, **kwargs):
        if path == source / ".mainflow" / "removed_assets":
            raise OSError("archive unavailable")
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fail_archive_mkdir)
    with pytest.raises(OSError, match="archive unavailable"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "Removed.cs").read_text() == "original"
    assert "Assets/Removed.cs" in bridge._read_mapping(project_id, workspace)["files"]


def test_import_publish_restores_archived_file_when_private_receipt_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_archived_rollback", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Removed.cs").write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "Removed.cs").unlink()

    def receipt_fails(*_args):
        raise OSError("private receipt write failed")

    monkeypatch.setattr(bridge, "_write_mapping", receipt_fails)
    with pytest.raises(OSError, match="private receipt write failed"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    assert (source / "Assets" / "Removed.cs").read_text() == "original"
    assert "Assets/Removed.cs" in bridge._read_mapping(project_id, workspace)["files"]


def test_import_publish_keeps_backup_after_partial_existing_write_failure(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_partial_write", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Game.cs").write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (copy / "Game.cs").write_text("agent edit")

    def partial_write(_working, destination, _baseline_hash):
        destination.write_text("partial")
        raise OSError("write and immediate recovery failed")

    monkeypatch.setattr(bridge, "_publish_file", partial_write)
    with pytest.raises(RuntimeError, match="복구 파일"):
        bridge.sync_imported_project(project_id, "publish", workspace)
    backups = list((source / ".mainflow" / "publish_transactions").rglob("original/Assets/Game.cs"))
    assert len(backups) == 1
    assert backups[0].read_text() == "original"
    assert (source / "Assets" / "Game.cs").read_text() == "partial"


def test_import_publish_new_file_is_not_exposed_when_staging_fails(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_staging_failure", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    source = tmp_path / "working.cs"
    source.write_text("complete content")
    destination = tmp_path / "Assets" / "Game.cs"

    def staging_fails(_descriptor):
        raise OSError("staging write failed")

    monkeypatch.setattr(bridge.os, "fsync", staging_fails)
    with pytest.raises(OSError, match="staging write failed"):
        bridge._publish_file(source, destination, None)
    assert not destination.exists()
    assert not list(destination.parent.glob(".mainflow-publish-*"))


def test_malformed_publication_request_does_not_stop_other_projects(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_malformed_queue", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "Game.cs").write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    (workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs").write_text("updated")
    queue = workspace / ".localweb" / "imported_sources"
    (queue / "20000101_99.publish.json").write_text("[]")
    (queue / f"{project_id}.publish.json").write_text('{"version":"revision:2"}')

    bridge.process_pending_publications(workspace)

    assert (queue / "20000101_99.publish.error.json").is_file()
    assert (source / "Assets" / "Game.cs").read_text() == "updated"
    assert bridge.publication_status(project_id, "revision:2", workspace) == {"status": "synced"}


def test_host_publication_status_requires_private_completion_record(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_receipt", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    project_id = bridge.import_project_folder(source, workspace)
    pending = workspace / ".localweb" / "imported_sources" / f"{project_id}.publish.json"
    pending.write_text('{"version":"revision:2"}')
    assert bridge.publication_status(project_id, "revision:2", workspace)["status"] == "pending"
    pending.unlink()
    assert bridge.publication_status(project_id, "revision:2", workspace)["status"] == "failed"


def test_pending_revision_publishes_without_browser_and_is_idempotent(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_pending", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    original = source / "Assets" / "Game.cs"
    original.write_text("original")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs"
    copy.write_text("agent revision")
    pending = workspace / ".localweb" / "imported_sources" / f"{project_id}.publish.json"
    pending.write_text('{"version":"revision:2"}')

    bridge.process_pending_publications(workspace)

    assert original.read_text() == "agent revision"
    assert not pending.exists()
    marker = json.loads(bridge._private_marker(project_id, workspace).read_text())
    assert marker["published_revision_version"] == "revision:2"
    original.write_text("later Unity Editor edit")
    pending.write_text('{"version":"revision:2"}')
    bridge.process_pending_publications(workspace)
    assert original.read_text() == "later Unity Editor edit"
    assert not pending.exists()
    with pytest.raises(ValueError, match="수정 버전"):
        bridge.publish_imported_revision(project_id, "obsolete:1", workspace)
    assert original.read_text() == "later Unity Editor edit"


def test_failed_imported_publish_can_be_cancelled_without_losing_workspace_copy(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_cancel", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    original = source / "Assets" / "Game.cs"
    original.write_text("initial")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets" / "Game.cs"
    copy.write_text("agent revision")
    original.write_text("Editor change")
    pending = workspace / ".localweb" / "imported_sources" / f"{project_id}.publish.json"
    pending.write_text('{"version":"revision:2"}')
    bridge.process_pending_publications(workspace)
    assert pending.is_file()
    assert pending.with_suffix(".error.json").is_file()
    with pytest.raises(ValueError, match="수정 버전"):
        bridge.cancel_pending_publication(project_id, "other:3", workspace)

    bridge.cancel_pending_publication(project_id, "revision:2", workspace)

    assert bridge.publication_status(project_id, "revision:2", workspace) == {"status": "cancelled"}
    assert not pending.exists()
    assert not pending.with_suffix(".error.json").exists()
    assert original.read_text() == "Editor change"
    assert copy.read_text() == "agent revision"
    with pytest.raises(ValueError, match="취소된 수정 버전"):
        bridge.publish_imported_revision(project_id, "revision:2", workspace)


def test_imported_publish_keeps_independent_unity_editor_changes(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "mainflow_folder_bridge_merge", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = tmp_path / "source"
    for directory in ("Assets", "Packages", "ProjectSettings"):
        (source / directory).mkdir(parents=True)
    (source / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.71f1")
    (source / "Assets" / "EditorChange.cs").write_text("before")
    (source / "Assets" / "AgentChange.cs").write_text("before")
    project_id = bridge.import_project_folder(source, workspace)
    copy = workspace / project_id / "game" / "unity_project" / "Assets"
    (source / "Assets" / "EditorChange.cs").write_text("edited in Unity")
    (copy / "AgentChange.cs").write_text("edited by agent")
    pending = workspace / ".localweb" / "imported_sources" / f"{project_id}.publish.json"
    pending.write_text('{"version":"revision:2"}')

    bridge.publish_imported_revision(project_id, "revision:2", workspace)

    assert (source / "Assets" / "EditorChange.cs").read_text() == "edited in Unity"
    assert (copy / "EditorChange.cs").read_text() == "edited in Unity"
    assert (source / "Assets" / "AgentChange.cs").read_text() == "edited by agent"


def test_import_project_restores_request_and_revision_messages(tmp_path):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    jobs = workspace / ".localweb" / "jobs"
    project_id = "20261129_100"
    project = workspace / project_id / "game" / "unity_project"
    (project / "ProjectSettings").mkdir(parents=True)
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.2.8f1")
    (project / ".mainflow").mkdir()
    (project / ".mainflow" / "conversation.json").write_text(
        json.dumps(
            {
                "name": "불러온 게임",
                "draft": {"condition": "보석 게임"},
                "request": _request_payload(),
                "state": {
                    "game_builder": "codex_cli",
                    "status": "completed",
                    "revision_messages": [
                        {"role": "user", "content": "색을 바꿔줘"},
                        {"role": "assistant", "content": "수정했습니다."},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    (project / ".mainflow" / "workflow.log").write_text("original log\n", encoding="utf-8")
    with (
        patch.object(service, "WORKSPACE_ROOT", workspace),
        patch.object(service, "JOB_ROOT", jobs),
    ):
        manager = service.WorkflowJobManager(Mock())
        imported = manager.import_project(project_id)
        assert imported["name"] == "불러온 게임"
        assert imported["draft"]["condition"] == "보석 게임"
        assert imported["job"]["revision_messages"][1]["content"] == "수정했습니다."
        assert "original log" in imported["job"]["logs"]
        job_id = imported["job"]["job_id"]
        manager.update_conversation(
            job_id,
            service.ProjectConversationUpdate(name="새 이름", draft={"condition": "새 요청"}),
        )
        saved = json.loads(
            (project / ".mainflow" / "conversation.json").read_text(encoding="utf-8")
        )
        assert saved["name"] == "새 이름"
        assert saved["draft"]["condition"] == "새 요청"
        assert manager.import_project(project_id)["job"]["job_id"] == job_id


def test_project_export_blocks_traversal_and_caches(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "export-test", "generate", tmp_path / "request.json", tmp_path, status="completed"
    )
    manager.jobs[job.job_id] = job
    (tmp_path / "Assets").mkdir()
    (tmp_path / "Assets/Main.cs").write_text("// source", encoding="utf-8")
    (tmp_path / "Library").mkdir()
    (tmp_path / "Library/cache").write_text("cache", encoding="utf-8")
    with patch.object(manager, "_unity_project_root", return_value=tmp_path):
        manifest = manager.project_export_manifest(job.job_id)
        assert manifest["files"] == ["Assets/Main.cs"]
        assert (
            manager.project_export_file(
                job.job_id, "Assets/Main.cs", manifest["snapshot"]
            ).read_text()
            == "// source"
        )
        manager.release_project_export(job.job_id, manifest["snapshot"])
        assert manager.project_export_file(job.job_id, "Assets/Main.cs").is_file()
        for invalid in (
            "Assets/../Library/cache",
            "Library/cache",
            "/etc/passwd",
            "Assets\\Main.cs",
        ):
            with pytest.raises(ValueError):
                manager.project_export_file(job.job_id, invalid)


def test_project_export_snapshot_survives_revision_and_is_released(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "snapshot", "generate", tmp_path / "request.json", tmp_path, status="completed"
    )
    manager.jobs[job.job_id] = job
    source = tmp_path / "Assets" / "Game.cs"
    source.parent.mkdir()
    source.write_text("before", encoding="utf-8")
    with patch.object(manager, "_unity_project_root", return_value=tmp_path):
        manifest = manager.project_export_manifest(job.job_id)
        source.write_text("after", encoding="utf-8")
        job.revision_status = "running"
        assert (
            manager.project_export_file(
                job.job_id, "Assets/Game.cs", manifest["snapshot"]
            ).read_text()
            == "before"
        )
        with pytest.raises(ValueError, match="수정"):
            manager.project_export_manifest(job.job_id)
        manager.release_project_export(job.job_id, manifest["snapshot"])
        with pytest.raises(ValueError, match="찾을 수"):
            manager.project_export_file(job.job_id, "Assets/Game.cs", manifest["snapshot"])
        with pytest.raises(ValueError):
            manager.project_export_file(job.job_id, "Assets/Game.cs", "../outside")


def test_project_export_copy_allows_polling_and_waits_before_revision(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "export-concurrency",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        status="completed",
        revision_status="idle",
    )
    manager.jobs[job.job_id] = job
    source = tmp_path / "Assets" / "Game.cs"
    source.parent.mkdir()
    source.write_text("before", encoding="utf-8")
    copy_started = threading.Event()
    allow_copy = threading.Event()
    polled = threading.Event()
    revision_started = threading.Event()
    errors = []
    result = {}
    real_copyfile = service.shutil.copyfile

    def slow_copyfile(src, dst):
        copy_started.set()
        if not allow_copy.wait(timeout=5):
            raise TimeoutError("export copy did not resume")
        return real_copyfile(src, dst)

    def export():
        try:
            result.update(manager.project_export_manifest(job.job_id))
        except Exception as error:
            errors.append(error)

    def poll():
        job.snapshot()
        polled.set()

    export_thread = threading.Thread(target=export, daemon=True)
    poll_thread = threading.Thread(target=poll, daemon=True)
    revision_thread = threading.Thread(
        target=manager._run_revision, args=(job, tmp_path, "next"), daemon=True
    )
    with (
        patch.object(manager, "_unity_project_root", return_value=tmp_path),
        patch.object(service.shutil, "copyfile", side_effect=slow_copyfile),
        patch.object(
            manager, "_run_revision_guarded", side_effect=lambda *_: revision_started.set()
        ),
    ):
        try:
            export_thread.start()
            assert copy_started.wait(timeout=2)
            poll_thread.start()
            assert polled.wait(timeout=2), "job status polling waited for project copy"
            job.revision_status = "running"
            job.active_revision_id = "next"
            revision_thread.start()
            assert not revision_started.wait(timeout=0.1)
        finally:
            allow_copy.set()
            export_thread.join(timeout=5)
            poll_thread.join(timeout=5)
            if revision_thread.ident is not None:
                revision_thread.join(timeout=5)
    assert not errors
    assert result["files"] == ["Assets/Game.cs"]
    assert revision_started.is_set()


def test_failed_job_logs_survive_manager_restart(tmp_path):
    service = _load_service_module()
    job_id = "a" * 32
    root = tmp_path / job_id
    root.mkdir()
    (root / "request.json").write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id,
        "test-generate",
        root / "request.json",
        root,
        status="failed",
        error="design failed",
        game_builder="codex_cli",
    )
    job.append_log("[WEB][ERROR] design failed")
    with patch.object(service, "JOB_ROOT", tmp_path):
        restored = service.WorkflowJobManager(Mock()).get(job_id)
    assert restored.status == "failed"
    assert restored.error == "design failed"
    assert restored.logs == ["[WEB][ERROR] design failed"]
    assert restored.game_builder == "codex_cli"


def test_legacy_job_restores_logs_without_state_file(tmp_path):
    service = _load_service_module()
    job_id = "b" * 32
    root = tmp_path / job_id
    root.mkdir()
    (root / "request.json").write_text("{}", encoding="utf-8")
    (root / "workflow.log").write_text("old failure log\n", encoding="utf-8")
    with patch.object(service, "JOB_ROOT", tmp_path):
        restored = service.WorkflowJobManager(Mock()).get(job_id)
    assert restored.status == "failed"
    assert restored.logs == ["old failure log"]


def test_cancel_revision_keeps_generated_project_available(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "cancel-revision",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        status="completed",
        revision_status="running",
    )
    manager.jobs[job.job_id] = job
    result = manager.cancel(job.job_id)
    assert result.status == "completed"
    assert result.revision_status == "cancelled"
    assert result.cancel_requested


def test_processing_time_excludes_repeated_approval_waits(tmp_path):
    service = _load_service_module()
    job = service.WorkflowJob(
        "timer", "generate", tmp_path / "request.json", tmp_path, progress_started_at=100
    )
    job.approval_wait_started_at = 110
    with patch.object(service.time, "monotonic", return_value=200):
        assert job.processing_seconds() == 10
        job.resume_after_approval()
    with patch.object(service.time, "monotonic", return_value=205):
        assert job.processing_seconds() == 15
    job.approval_wait_started_at = 205
    with patch.object(service.time, "monotonic", return_value=305):
        assert job.processing_seconds() == 15
        job.resume_after_approval()
    with patch.object(service.time, "monotonic", return_value=310):
        assert job.processing_seconds() == 20


def test_failed_project_can_receive_revision(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "repair-failed",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        status="failed",
        game_builder="codex_cli",
        project_id="20261126_04",
    )
    manager.jobs[job.job_id] = job
    with (
        patch.object(manager, "_unity_project_root", return_value=tmp_path),
        patch.object(service.threading, "Thread"),
    ):
        result = manager.revise(job.job_id, "컴파일 오류 수정해줘")
    assert result.revision_status == "running"
    assert result.revision_messages[-1]["content"] == "컴파일 오류 수정해줘"


def test_revision_image_is_saved_with_message_and_can_be_reopened(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job_root = tmp_path / "job"
    project_root = tmp_path / "unity"
    job_root.mkdir()
    project_root.mkdir()
    job = service.WorkflowJob(
        "image-revision",
        "generate",
        job_root / "request.json",
        job_root,
        status="completed",
        game_builder="codex_cli",
        project_id="20261201_05",
    )
    manager.jobs[job.job_id] = job
    image_bytes = b"\x89PNG\r\n\x1a\n" + b"image content"
    image = service.UploadedImage(
        name="screen.png",
        media_type="image/png",
        data_base64=base64.b64encode(image_bytes).decode("ascii"),
    )
    with (
        patch.object(manager, "_unity_project_root", return_value=project_root),
        patch.object(service.threading, "Thread"),
    ):
        result = manager.revise(job.job_id, "UI를 이 사진처럼 바꿔줘", image)
        attachment = result.revision_messages[-1]["attachment"]
        path, media_type = manager.revision_image(job.job_id, attachment["id"])
    assert path.read_bytes() == image_bytes
    assert media_type == "image/png"
    assert attachment["name"] == "screen.png"
    assert "data_base64" not in job_root.joinpath("job_state.json").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="이미지 ID"):
        manager.revision_image(job.job_id, "../request.json")


def test_revision_rejects_invalid_image_without_starting_job(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "bad-image",
        "generate",
        tmp_path / "request.json",
        tmp_path,
        status="completed",
        game_builder="codex_cli",
        project_id="20261201_05",
    )
    manager.jobs[job.job_id] = job
    bad_image = service.UploadedImage(
        name="broken.png",
        media_type="image/png",
        data_base64=base64.b64encode(b"text").decode("ascii"),
    )
    with patch.object(manager, "_unity_project_root", return_value=tmp_path):
        with pytest.raises(ValueError, match="not PNG"):
            manager.revise(job.job_id, "이미지 확인", bad_image)
    assert job.revision_status == "idle"
    assert job.revision_messages == []


def test_revision_request_accepts_image_without_text_and_ui_has_attachment_control():
    service = _load_service_module()
    image = service.UploadedImage(
        name="layout.png",
        media_type="image/png",
        data_base64=base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii"),
    )
    assert service.ProjectRevisionRequest(message="", image=image).image == image
    with pytest.raises(ValueError, match="추가 요청"):
        service.ProjectRevisionRequest(message=" ")
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="attach-project-image"' in html
    assert 'id="revision-image-input"' in html


def test_revision_setup_exception_is_reported(tmp_path):
    service = _load_service_module()
    manager = service.WorkflowJobManager(Mock())
    job = service.WorkflowJob(
        "chat-test",
        "generate",
        tmp_path / "missing.json",
        tmp_path,
        game_builder="claude_code",
        status="completed",
        revision_status="running",
    )
    manager._run_revision(job, tmp_path)
    assert job.revision_status == "failed"
    assert job.revision_messages[-1]["role"] == "assistant"


def test_web_ui_exposes_completion_notifications() -> None:
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="completion-notifications"' in html
    assert "Notification.requestPermission()" in script
    assert 'notifyJobMilestone(job, "feature")' in script
    assert 'notifyJobMilestone(job, "terminal")' in script
    assert "playNotificationTone" in script
    assert 'navigator.serviceWorker.register("/notification-sw.js")' in script
    assert "registration.showNotification(title" in script
    assert 'id="notification-status"' in html


def test_notification_service_worker_is_served_from_origin_root() -> None:
    from fastapi.testclient import TestClient

    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_app_notifications", LOCAL_WEB_ROOT / "app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    response = TestClient(module.app).get("/notification-sw.js")
    assert response.status_code == 200
    assert response.headers["service-worker-allowed"] == "/"
    assert "notificationclick" in response.text


def test_web_ui_opens_unity_through_windows_bridge() -> None:
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'result.status === "host_bridge_required"' in script
    assert "127.0.0.1:8769/open-unity-editor" in script
    assert "다운로드된 .cmd 파일을 실행하세요" not in script


def test_unity_editor_endpoint_returns_host_bridge_request(monkeypatch) -> None:
    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_app_unity_bridge", LOCAL_WEB_ROOT / "app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module.job_manager,
        "open_unity_editor",
        lambda _job_id: {
            "status": "host_bridge_required",
            "project_root": r"C:\workspace\project",
        },
    )
    assert module.open_job_unity_project("test") == {
        "status": "host_bridge_required",
        "project_root": r"C:\workspace\project",
    }


def test_web_ui_exposes_provider_specific_harness_settings() -> None:
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="agent-harness-settings"' in html
    assert 'name="agent_model"' in html
    assert 'name="agent_reasoning_effort"' in html
    assert 'name="agent_fast_mode"' in html
    for model in (
        "default",
        "gpt-6.1-sol",
        "gpt-6-astra",
        "gpt-6.1-terra",
        "gpt-6-sol",
        "gpt-6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
    ):
        assert f'["{model}",' in script
    assert '["sonnet", "Claude Sonnet · 균형형"]' in script
    assert 'defaultModel: "gpt-5.6-luna"' in script
    assert "updateAgentHarnessSettings" in script


def test_web_ui_allows_optional_reference_image_for_every_style() -> None:
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    custom_input = html.split('id="custom-image"', maxsplit=1)[1].split(">", maxsplit=1)[0]
    assert "disabled" not in custom_input
    assert "customImage.required = customSelected" in script
    assert 'customImage.value = ""' not in script


def test_web_ui_formats_fastapi_validation_errors() -> None:
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert "function formatApiError(payload, status)" in script
    assert 'item.loc.filter((part) => part !== "body").join(".")' in script
    assert 'messages.join("\\n")' in script
    assert "new Error(formatApiError(payload, response.status))" in script


def test_web_ui_keeps_feature_cards_and_exposes_reject_feedback() -> None:
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="reject-feedback"' in html
    assert 'id="game-assembly"' in html
    assert "renderFeatureWorkspace(job)" in script
    assert "feature_validation_complete" in script
    assert "beginFeatureMerge(job)" in script
    assert "JSON.stringify({ feedback })" in script
    assert "feature-card--${escapeHtml(status)}" in script
    assert "renderChecklistCriterion" in script


def test_web_ui_uses_one_generate_button_with_independent_options() -> None:
    html = (LOCAL_WEB_ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (LOCAL_WEB_ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert html.count('id="generate-button"') == 1
    assert 'id="generation-options-toggle"' in html
    for option in ("image", "sound", "feature-validation", "visual-validation"):
        assert f'id="option-{option}"' in html
    assert 'id="test-generate-button"' not in html
    assert 'id="fast-track-button"' not in html
    assert 'mode: "generate"' in script


@pytest.mark.parametrize(
    ("mode", "visual_enabled", "expected_flag"),
    [
        ("generate", False, "--skip-visual-validation"),
        ("generate", True, "--visual-validation"),
        ("test-generate", False, "--game-test"),
        ("fast-track", False, "--fast-track"),
    ],
)
def test_web_generation_only_skips_optional_vlm(
    tmp_path: Path, mode: str, visual_enabled: bool, expected_flag: str
) -> None:
    service = _load_service_module()
    job_root = tmp_path / f"{mode}-{visual_enabled}"
    job_root.mkdir()
    (job_root / "feature_preview.json").write_text(
        json.dumps({"logic_analysis_path": str(job_root / "approved.json")}), encoding="utf-8"
    )
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id="test-job",
        mode=mode,
        request_file=request_file,
        job_root=job_root,
        status="running",
        stage="workflow",
        feature_checklist_count=40,
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.settings = Mock()
    manager.settings.process_environment.return_value = {
        "MAINFLOW_VISUAL_VALIDATION": "1" if visual_enabled else "0"
    }

    with (
        patch.object(manager, "_stream_process", return_value=1) as stream,
        patch.object(service, "_summarize_workflow_result", return_value={"project_id": None}),
        patch.object(service, "_append_workflow_summary"),
    ):
        manager._run_generation(job)

    command = stream.call_args.args[1]
    environment = stream.call_args.args[2]
    assert environment["MAINFLOW_FEATURE_CHECKLIST_TOTAL_ITEMS"] == "40"
    assert expected_flag in command
    assert ("--game-test" in command) == (mode == "test-generate")
    assert ("--fast-track" in command) == (mode == "fast-track")
    assert ("--visual-validation" in command) == (mode == "generate" and visual_enabled)
    assert ("--skip-visual-validation" in command) == (mode == "generate" and not visual_enabled)


def test_web_generation_request_checklist_count_choices() -> None:
    service = _load_service_module()
    request = service.GenerationRequest(mode="generate", **_request_payload())
    assert request.feature_checklist_count == 10
    assert service.GenerationRequest(mode="fast-track", **_request_payload()).mode == "fast-track"
    for count in (10, 20, 30, 40, 50):
        selected = service.GenerationRequest(
            mode="generate", feature_checklist_count=count, **_request_payload()
        )
        assert selected.feature_checklist_count == count
    with pytest.raises(ValueError):
        service.GenerationRequest(mode="generate", feature_checklist_count=15, **_request_payload())


def test_generate_options_control_independent_workflow_switches(tmp_path: Path) -> None:
    service = _load_service_module()
    options = service.GenerationOptions(
        image=False,
        sound=True,
        feature_validation=False,
        feature_validation_retries=2,
        visual_validation=True,
        visual_repair_rounds=1,
    )
    request = service.GenerationRequest(
        mode="generate", game_builder="codex_cli", options=options, **_request_payload()
    )
    assert request.options == options
    assert service.MODEL_ROLES["visual_validation"].default_provider == "codex_cli"
    with pytest.raises(ValueError, match="Checklist 기반 Generate"):
        service.GenerationRequest(
            mode="generate", game_builder="pipeline", options=options, **_request_payload()
        )
    with pytest.raises(ValueError):
        service.GenerationOptions(feature_validation_retries=11)
    with pytest.raises(ValueError):
        service.GenerationOptions(visual_repair_rounds=4)

    job_root = tmp_path / "options"
    job_root.mkdir()
    (job_root / "feature_preview.json").write_text(
        json.dumps({"logic_analysis_path": str(job_root / "approved.json")}), encoding="utf-8"
    )
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id="option-job",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        generation_options=options.model_dump(),
        status="running",
        stage="workflow",
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.settings = Mock()
    manager.settings.process_environment.return_value = {}
    with (
        patch.object(manager, "_stream_process", return_value=1) as stream,
        patch.object(service, "_summarize_workflow_result", return_value={"project_id": None}),
        patch.object(service, "_append_workflow_summary"),
    ):
        manager._run_generation(job)
    command = stream.call_args.args[1]
    assert "--configurable-generate" in command
    assert "--skip-image-assets" in command
    assert "--skip-sound-assets" not in command
    assert "--skip-feature-validation" in command
    assert "--visual-validation" in command
    assert command[command.index("--feature-validation-retries") + 1] == "2"
    assert command[command.index("--visual-repair-rounds") + 1] == "1"


def test_completed_job_marks_disabled_feature_checks_as_skipped(tmp_path: Path) -> None:
    service = _load_service_module()
    job = service.WorkflowJob(
        job_id="skip-job",
        mode="generate",
        request_file=tmp_path / "request.json",
        job_root=tmp_path,
        status="completed",
        generation_options=service.GenerationOptions(feature_validation=False).model_dump(),
    )
    assert service._feature_card_state(
        job, checklist_exists=True, criteria_count=30, results=[]
    ) == (
        "skipped",
        "Unity 기능 검증 생략 · 컴파일 확인",
        "skipped",
    )


def test_settings_store_never_returns_api_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    service = _load_service_module()
    state_root = tmp_path / ".localweb"
    monkeypatch.setattr(service, "LOCAL_WEB_STATE_ROOT", state_root)
    monkeypatch.setattr(service, "SETTINGS_PATH", state_root / "settings.json")
    monkeypatch.setattr(service, "SECRETS_PATH", state_root / "secrets.env")

    store = service.LocalWebSettingsStore()
    roles = store.load_roles()
    roles["condition_feature_analysis"] = service.RoleSelection(
        provider="openai",
        model="gpt-6.1-sol",
    )
    store.save(
        service.ModelSettingsUpdate(
            roles=roles,
            api_keys={"openai": "test-secret-key"},
        )
    )

    public_payload = store.public_catalog()
    assert public_payload["api_keys"]["openai"] == {"configured": True}
    assert "test-secret-key" not in json.dumps(public_payload)
    assert store.process_environment()["OPENAI_API_KEY"] == "test-secret-key"
    assert "test-secret-key" not in (state_root / "settings.json").read_text(encoding="utf-8")


def test_hidden_model_role_is_preserved_when_web_omits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _load_service_module()
    state_root = tmp_path / ".localweb"
    monkeypatch.setattr(service, "LOCAL_WEB_STATE_ROOT", state_root)
    monkeypatch.setattr(service, "SETTINGS_PATH", state_root / "settings.json")
    monkeypatch.setattr(service, "SECRETS_PATH", state_root / "secrets.env")

    store = service.LocalWebSettingsStore()
    roles = store.load_roles()
    hidden = service.RoleSelection(provider="openai", model="gpt-image-2.5-sunburst")
    roles["visual_target_image"] = hidden
    store.save(service.ModelSettingsUpdate(roles=roles, api_keys={"openai": "test-secret-key"}))

    visible_roles = {
        name: selection
        for name, selection in store.load_roles().items()
        if name != "visual_target_image"
    }
    visible_roles["visual_validation"] = service.RoleSelection(
        provider="codex_cli", model="gpt-5.6-luna"
    )
    store.save(service.ModelSettingsUpdate(roles=visible_roles))

    saved_roles = store.load_roles()
    assert saved_roles["visual_target_image"] == hidden
    assert saved_roles["visual_validation"].model == "gpt-5.6-luna"
    persisted = json.loads((state_root / "settings.json").read_text(encoding="utf-8"))
    assert persisted["roles"]["visual_target_image"] == hidden.model_dump()

    del visible_roles["visual_validation"]
    with pytest.raises(ValueError, match="roles mismatch"):
        service.ModelSettingsUpdate(roles=visible_roles)


def test_preview_and_confirmed_logic_use_identical_features(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    workspace = tmp_path / "workspace"
    request_file = tmp_path / "request.json"
    output_file = tmp_path / "preview.json"
    request_file.write_text(
        json.dumps(_request_payload(), ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setenv("MAINFLOW_CONDITION_FEATURE_PROVIDER", "off")
    monkeypatch.setenv("MAINFLOW_GENRE_FEATURE_PROVIDER", "off")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "preview_features",
            "--request-file",
            str(request_file),
            "--workspace",
            str(workspace),
            "--output-file",
            str(output_file),
        ],
    )

    assert preview_main() == 0
    preview = json.loads(output_file.read_text(encoding="utf-8"))
    approved_logic = json.loads(Path(preview["logic_analysis_path"]).read_text(encoding="utf-8"))

    monkeypatch.setenv("MAINFLOW_WORKSPACE", str(workspace))
    monkeypatch.setenv("MAINFLOW_APPROVED_LOGIC_ANALYSIS", preview["logic_analysis_path"])
    monkeypatch.setenv("MAINFLOW_CONDITION_FEATURE_PROVIDER", "local")
    monkeypatch.setenv("MAINFLOW_GENRE_FEATURE_PROVIDER", "local")
    state = cast(WorkflowState, dict(_request_payload()))
    with (
        patch(
            "mainflow.nodes.logic_analysis.create_condition_feature_analyzer_from_environment"
        ) as condition_factory,
        patch(
            "mainflow.nodes.logic_analysis.create_genre_feature_enricher_from_environment"
        ) as genre_factory,
    ):
        for node in (user_input_node, parse_input_node, analysis_node, logic_analysis_node):
            state.update(node(state))
    condition_factory.assert_not_called()
    genre_factory.assert_not_called()
    actual = cast(LogicAnalysis, ArtifactManager().read_json(state["logic_analysis"]))

    assert actual["features"] == approved_logic["features"]
    condition_report = ArtifactManager().read_project_file(
        state["project_id"],
        "data/condition_feature_analysis.json",
    )
    assert json.loads(condition_report)["status"] == "approved_preview"


def test_approved_preview_accepts_large_feature_list_shown_to_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    source = workspace / "20261119_11" / "data" / "logic_analysis.json"
    source.parent.mkdir(parents=True)
    request = cast(ParsedRequest, _request_payload())
    features = [
        {
            "feature_id": f"user-feature-{index:03d}",
            "name": f"Feature {index}",
            "description": f"Implement feature {index}",
            "source_text": "User condition",
        }
        for index in range(1, 109)
    ]
    payload = {
        "genre": request["genre"],
        "viewpoint": request["viewpoint"],
        "mood_style": request["mood_style"],
        "features": features,
    }
    source.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("MAINFLOW_APPROVED_LOGIC_ANALYSIS", str(source))
    manager = ArtifactManager(workspace)

    approved = _load_approved_logic_analysis(manager, request)
    assert approved is not None
    assert len(approved["features"]) == 108

    payload["features"] = [
        {**features[0], "feature_id": f"user-feature-{index:03d}"}
        for index in range(1, MAX_APPROVED_FEATURES + 2)
    ]
    source.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="approval limit|too many Features"):
        _load_approved_logic_analysis(manager, request)


def test_generation_request_rejects_custom_style_without_file():
    service = _load_service_module()
    with pytest.raises(ValueError, match="Custom image style"):
        service.GenerationRequest(
            mode="generate",
            image_style="Custom",
            mood_style="Fantasy",
            genre="플랫포머",
            viewpoint="사이드뷰",
            condition="점프 게임",
        )


def test_generation_request_accepts_codex_cli_builder():
    service = _load_service_module()
    request = service.GenerationRequest(
        mode="generate",
        game_builder="codex_cli",
        agent_model="gpt-6.1-sol",
        agent_reasoning_effort="high",
        agent_fast_mode=True,
        **_request_payload(),
    )
    assert request.game_builder == "codex_cli"
    assert request.agent_model == "gpt-6.1-sol"
    assert request.agent_reasoning_effort == "high"
    assert request.agent_fast_mode is True


def test_generation_request_accepts_claude_code_builder():
    service = _load_service_module()
    request = service.GenerationRequest(
        mode="generate",
        game_builder="claude_code",
        agent_model="opus",
        agent_reasoning_effort="xhigh",
        **_request_payload(),
    )
    assert request.game_builder == "claude_code"
    assert request.agent_model == "opus"
    assert request.agent_reasoning_effort == "xhigh"


def test_generation_request_rejects_fast_mode_for_claude_code():
    service = _load_service_module()
    with pytest.raises(ValueError, match="Fast mode is only supported"):
        service.GenerationRequest(
            mode="generate",
            game_builder="claude_code",
            agent_fast_mode=True,
            **_request_payload(),
        )


def test_generation_request_rejects_explicit_conflicting_genre():
    service = _load_service_module()
    with pytest.raises(ValueError, match="장르 '뱀서류'.*'플랫포머'"):
        service.GenerationRequest(
            mode="generate",
            game_builder="codex_cli",
            image_style="Pixel Art",
            mood_style="Fantasy",
            genre="뱀서류",
            viewpoint="사이드뷰",
            condition="붕괴하는 탑을 탈출하는 액션 플랫포머 게임",
        )


def test_feature_reject_request_normalizes_one_line_feedback():
    service = _load_service_module()

    request = service.FeatureRejectRequest(feedback="  공격은 빼고\n탐험을 추가해줘  ")

    assert request.feedback == "공격은 빼고 탐험을 추가해줘"


def test_reject_keeps_cards_and_applies_feedback_to_preview_request(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text(
        json.dumps(_request_payload(), ensure_ascii=False),
        encoding="utf-8",
    )
    features = [
        {
            "feature_id": "jump",
            "name": "점프",
            "description": "플레이어가 발판을 건넌다.",
            "origin": "user",
        }
    ]
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="awaiting_confirmation",
        stage="feature_confirmation",
        features=features,
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()

    with patch.object(manager, "_start_preview") as start_preview:
        result = manager.reject(job.job_id, "공격은 빼고 탐험 기능을 추가해줘")

    start_preview.assert_called_once_with(job)
    assert result.features == features
    assert result.status == "analyzing_features"
    assert result.feature_revision == 1
    assert result.feature_revision_feedback == ["공격은 빼고 탐험 기능을 추가해줘"]
    preview_request = manager._feature_preview_request(job)
    payload = json.loads(preview_request.read_text(encoding="utf-8"))
    assert _request_payload()["condition"] in payload["condition"]
    assert "Feature 재구성 요청: 공격은 빼고 탐험 기능을 추가해줘" in payload["condition"]
    assert payload["condition"].index("공격은 빼고") < payload["condition"].index(
        _request_payload()["condition"]
    )
    feedback_record = json.loads(
        (job_root / "feature_revision_feedback.json").read_text(encoding="utf-8")
    )
    assert feedback_record["revision"] == 1


def test_latest_reject_numeric_changes_override_earlier_condition(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request = _request_payload()
    request["condition"] = "약 5분 게임. 최소 4개 구역. 시간의 파편 12개를 배치한다."
    request_file.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        feature_revision=2,
        feature_revision_feedback=[
            "게임 시간을 약 8분으로 변경",
            "게임 시간을 약 10분으로 변경하고 6개 구역과 시간의 파편 20개를 배치",
        ],
    )

    revised_path = service.WorkflowJobManager._feature_preview_request(job)
    condition = json.loads(revised_path.read_text(encoding="utf-8"))["condition"]

    assert condition.index("10분") < condition.index("8분") < condition.index("5분")
    assert requested_play_minutes(condition) == 10
    assert requested_zone_count(condition, default=3) == 6
    assert requested_collectible_count(condition) == 20
    assert json.loads(request_file.read_text(encoding="utf-8"))["condition"] == request["condition"]


def test_confirmed_generation_uses_revised_condition(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text(json.dumps(_request_payload(), ensure_ascii=False), encoding="utf-8")
    (job_root / "feature_preview.json").write_text(
        json.dumps({"logic_analysis_path": str(job_root / "approved.json")}), encoding="utf-8"
    )
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        feature_revision=1,
        feature_revision_feedback=["공격은 빼고 탐험 기능을 추가해줘"],
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.settings = Mock(process_environment=Mock(return_value={}))

    with (
        patch.object(manager, "_stream_process", side_effect=RuntimeError("captured")) as stream,
        pytest.raises(RuntimeError, match="captured"),
    ):
        manager._run_generation(job)

    command = stream.call_args.args[1]
    selected_request = Path(command[command.index("--request-file") + 1])
    assert selected_request != request_file
    assert (
        "공격은 빼고 탐험 기능을 추가해줘"
        in json.loads(selected_request.read_text(encoding="utf-8"))["condition"]
    )


def test_completed_job_without_unity_feature_results_is_not_marked_passed(tmp_path: Path):
    service = _load_service_module()
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=tmp_path / "request.json",
        job_root=tmp_path,
        status="completed",
        features=[{"feature_id": "jump", "name": "점프", "description": "점프한다."}],
    )

    snapshot = job.snapshot()

    assert snapshot["feature_validation_complete"] is False
    assert snapshot["feature_cards"][0]["status"] == "pending"


def test_feature_dashboard_reads_checklists_and_validation_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    project_id = "20261118_01"
    checklist_root = workspace / project_id / "validation" / "feature_checklists"
    generated = checklist_root / "generated"
    checked = checklist_root / "checked"
    generated.mkdir(parents=True)
    checked.mkdir(parents=True)
    criteria = [
        {
            "criterion_id": "DFC001_01",
            "feature_ids": ["jump"],
            "title": "점프 입력",
            "category": "interaction",
            "setup": "플레이어를 바닥에 둔다.",
            "action": "점프 키를 누른다.",
            "expected": "플레이어가 상승한다.",
            "evidence": "플레이어 Y 좌표",
        },
        {
            "criterion_id": "DFC001_02",
            "feature_ids": ["jump"],
            "title": "착지 복귀",
            "category": "recovery",
            "setup": "플레이어를 공중에 둔다.",
            "action": "시간을 진행한다.",
            "expected": "바닥에 착지한다.",
            "evidence": "접지 상태",
        },
    ]
    (generated / "checklist.json").write_text(
        json.dumps(
            {
                "feature_checklists": [
                    {
                        "feature_id": "jump",
                        "feature_name": "점프",
                        "criteria": criteria,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (checked / "results.json").write_text(
        json.dumps(
            {
                "attempts": [
                    {
                        "attempt": 0,
                        "results": [
                            {
                                "feature_id": criterion["criterion_id"],
                                "feature_name": criterion["title"],
                                "status": "passed",
                                "message": "Passed",
                            }
                            for criterion in criteria
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace.resolve())
    job_root = tmp_path / "job-dashboard"
    job_root.mkdir()
    job = service.WorkflowJob(
        job_id="dashboard-job",
        mode="generate",
        request_file=job_root / "request.json",
        job_root=job_root,
        status="running",
        stage="workflow",
        project_id=project_id,
        features=[
            {
                "feature_id": "jump",
                "name": "점프",
                "description": "플레이어가 점프한다.",
                "origin": "user",
            }
        ],
    )

    snapshot = job.snapshot()

    assert snapshot["feature_validation_complete"] is True
    card = snapshot["feature_cards"][0]
    assert card["status"] == "passed"
    assert card["checklist_status"] == "passed"
    assert card["checklist_count"] == 2
    assert card["checklist"][0]["status"] == "passed"
    summary = job.snapshot(detail_feature_ids=set())
    summary_card = summary["feature_cards"][0]
    assert summary["feature_validation_complete"] is True
    assert summary_card["checklist_count"] == 2
    assert summary_card["checklist"] == []
    assert len(job.snapshot(detail_feature_ids={"jump"})["feature_cards"][0]["checklist"]) == 2


def test_recovers_project_id_from_failed_workflow_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    project = workspace / "20261105_77" / "game" / "unity_project"
    (project / "ProjectSettings").mkdir(parents=True)
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 6000.0.71f1\n", encoding="utf-8"
    )
    report = tmp_path / "unity_project_path.txt"
    report.write_text(str(project), encoding="utf-8")
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace.resolve())

    assert service._project_id_from_unity_report(report) == "20261105_77"


def test_docker_mountinfo_resolves_windows_workspace_path() -> None:
    service = _load_service_module()
    mountinfo = (
        "486 476 0:68 /Users/leedo/Documents/CapstonDesignII/feat-WebManage/workspace "
        "/app/workspace rw,noatime - 9p C:\\134 rw,aname=drvfs;path=C:\\;uid=0"
    )

    result = service._host_workspace_from_mountinfo(mountinfo, Path("/app/workspace"))

    assert str(result) == (r"C:\Users\leedo\Documents\CapstonDesignII\feat-WebManage\workspace")


def test_project_folder_endpoint_returns_host_bridge_request(monkeypatch) -> None:
    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_app_project_folder", LOCAL_WEB_ROOT / "app.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module.job_manager,
        "open_project_folder",
        lambda _job_id: {"status": "host_bridge_required", "project_root": r"C:\workspace\project"},
    )

    result = module.open_job_project_folder("test")
    assert result == {"status": "host_bridge_required", "project_root": r"C:\workspace\project"}


def test_folder_bridge_restricts_paths_to_workspace(tmp_path: Path) -> None:
    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_folder_bridge", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    workspace = tmp_path / "workspace"
    project = workspace / "game" / "unity_project"
    (project / "ProjectSettings").mkdir(parents=True)
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text("6000.0", encoding="utf-8")
    assert module.resolve_project_folder(str(project), workspace) == project.resolve()
    with pytest.raises(ValueError, match="Workspace"):
        module.resolve_project_folder(str(tmp_path), workspace)


def test_folder_bridge_launches_matching_unity_editor(tmp_path: Path, monkeypatch) -> None:
    sys.path.insert(0, str(LOCAL_WEB_ROOT))
    spec = importlib.util.spec_from_file_location(
        "mainflow_local_web_unity_bridge", LOCAL_WEB_ROOT / "host_folder_bridge.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    project = tmp_path / "workspace" / "game" / "unity_project"
    (project / "ProjectSettings").mkdir(parents=True)
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 6000.0.71f1\n", encoding="utf-8"
    )
    editor_root = tmp_path / "Unity" / "Editor"
    editor = editor_root / "6000.0.71f1" / "Editor" / "Unity.exe"
    editor.parent.mkdir(parents=True)
    editor.touch()
    monkeypatch.delenv("UNITY_EDITOR_PATH", raising=False)
    with patch.object(module.subprocess, "Popen") as launch:
        assert module.launch_unity_editor(project, editor_root=editor_root) == project
    expected = [str(editor), "-projectPath", str(project)]
    if os.name == "nt":
        expected.extend(["-buildTarget", "win64"])
        assert "creationflags" in launch.call_args.kwargs
    else:
        assert launch.call_args.kwargs["start_new_session"] is True
        assert "creationflags" not in launch.call_args.kwargs
    assert launch.call_args.args[0] == expected
    with (
        patch.object(module, "os", SimpleNamespace(name="posix", environ=os.environ)),
        patch.object(module.subprocess, "Popen") as linux_launch,
    ):
        assert module.launch_unity_editor(project, editor_root=editor_root) == project
    assert linux_launch.call_args.args[0] == [str(editor), "-projectPath", str(project)]
    assert linux_launch.call_args.kwargs["start_new_session"] is True
    assert "creationflags" not in linux_launch.call_args.kwargs


def test_cancel_stops_running_process_tree_and_preserves_cancelled_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    process = Mock(pid=1234)
    process.poll.return_value = None
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="running",
        stage="workflow",
        process=process,
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()

    with patch.object(service, "_terminate_process_tree") as terminate:
        result = manager.cancel(job.job_id)

    terminate.assert_called_once_with(process)
    assert result.status == "cancelled"
    assert result.stage == "cancelled"
    assert result.cancel_requested is True
    service.WorkflowJobManager._fail(result, "late worker failure")
    assert result.status == "cancelled"


def test_workflow_progress_tracks_agent_and_validation_milestones(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job-progress"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id="progress-job",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="running",
        stage="workflow",
        progress_percent=18,
    )

    job.append_log("[FLOW] 설치된 Codex CLI가 Unity 프로젝트 전체 문맥을 읽습니다.")
    job.append_log("[AGENT][context] 관련 Unity 소스를 읽고 있습니다.")
    job.append_log("[AGENT][edit] Unity 스크립트를 수정하고 있습니다.")
    job.append_log("[FLOW] Unity 컴파일·Play Mode 검증 후 수정합니다.")
    snapshot = job.snapshot()

    assert snapshot["progress_percent"] == 58
    assert snapshot["progress_label"] == "Unity 컴파일·실행 검증"
    assert snapshot["elapsed_seconds"] >= 0
    assert snapshot["estimated_total_seconds"] >= 1200


def test_workflow_elapsed_time_includes_feature_analysis_after_confirmation(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job-progress-clock"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    started_at = time.monotonic() - 125
    job = service.WorkflowJob(
        job_id="progress-clock-job",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="awaiting_confirmation",
        stage="feature_confirmation",
        progress_started_at=started_at,
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()

    with patch.object(service.threading, "Thread"):
        manager.confirm(job.job_id)

    assert job.progress_started_at == started_at
    assert job.snapshot()["elapsed_seconds"] >= 125


def test_webgl_preview_progress_tracks_compile_link_and_publish(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "preview-progress"
    job_root.mkdir()
    job = service.WorkflowJob(
        job_id="preview-progress-job",
        mode="generate",
        request_file=job_root / "request.json",
        job_root=job_root,
        status="failed",
        preview_status="building",
        preview_progress_percent=3,
        preview_started_at=time.monotonic() - 20,
    )

    job.append_log("WEBGL_PREVIEW_STAGE:script_conversion")
    job.append_log("[42/248] C_WebGL_wasm generated.o")
    job.append_log("emcc -O0 -o build.js")
    snapshot = job.snapshot()

    assert snapshot["preview_progress_percent"] == 78
    assert snapshot["preview_progress_label"] == "WebAssembly 링크"
    assert snapshot["preview_elapsed_seconds"] >= 20
    assert snapshot["preview_estimated_total_seconds"] >= 360


def test_cancel_awaiting_confirmation_does_not_need_process(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="awaiting_confirmation",
        stage="feature_confirmation",
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()

    assert manager.cancel(job.job_id).status == "cancelled"


def test_cancel_webgl_preview_preserves_completed_game_state(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    process = Mock(pid=1234)
    process.poll.return_value = None
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="completed",
        stage="completed",
        project_id="20261109_03",
        preview_status="building",
        process=process,
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()

    with patch.object(service, "_terminate_process_tree") as terminate:
        result = manager.cancel(job.job_id)

    terminate.assert_called_once_with(process)
    assert result.status == "completed"
    assert result.preview_status == "cancelled"
    assert result.preview_cancel_requested is True


def test_failed_job_can_start_diagnostic_webgl_preview(tmp_path: Path):
    service = _load_service_module()
    job_root = tmp_path / "job"
    job_root.mkdir()
    request_file = job_root / "request.json"
    request_file.write_text("{}", encoding="utf-8")
    job = service.WorkflowJob(
        job_id="job-id",
        mode="generate",
        request_file=request_file,
        job_root=job_root,
        status="failed",
        stage="failed",
        project_id="20261109_08",
        error="runtime validation failed",
    )
    manager = object.__new__(service.WorkflowJobManager)
    manager.jobs = {job.job_id: job}
    manager.lock = service.threading.RLock()
    thread = Mock()

    with patch.object(service.threading, "Thread", return_value=thread):
        result = manager.build_webgl(job.job_id)

    thread.start.assert_called_once_with()
    assert result.status == "failed"
    assert result.preview_status == "building"
    assert result.error == "runtime validation failed"
    assert "진단용 프로젝트" in result.logs[-1]


def test_preview_file_resolution_is_confined_to_webgl_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    preview = workspace / "20261109_03" / "game" / "webgl"
    preview.mkdir(parents=True)
    index = preview / "index.html"
    index.write_text("preview", encoding="utf-8")
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace.resolve())

    assert service.resolve_webgl_preview_file("20261109_03") == index.resolve()
    with pytest.raises(ValueError, match="WebGL 출력 폴더 밖"):
        service.resolve_webgl_preview_file("20261109_03", "../../unity_project/secret.txt")
    with pytest.raises(ValueError, match="프로젝트 ID"):
        service.resolve_webgl_preview_file("../escape")


def test_preview_is_stale_after_scene_or_asset_manifest_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    project = workspace / "20261203_10" / "game"
    preview = project / "webgl" / "index.html"
    scene = project / "unity_project" / "Assets" / "Scenes" / "Bootstrap.unity"
    generated = project / "unity_project" / "Assets" / "GameTemplate" / "Generated"
    manifest = generated / "AssetBindingManifest.json"
    request = generated / "GenerationRequest.json"
    for path in (preview, scene, manifest):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test", encoding="utf-8")
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace.resolve())
    os.utime(scene, ns=(100, 100))
    os.utime(manifest, ns=(100, 100))
    os.utime(preview, ns=(200, 200))

    assert not service._preview_is_stale("20261203_10")
    os.utime(scene, ns=(300, 300))
    assert service._preview_is_stale("20261203_10")
    os.utime(scene, ns=(100, 100))
    os.utime(manifest, ns=(300, 300))
    assert service._preview_is_stale("20261203_10")
    os.utime(manifest, ns=(100, 100))
    request.write_text("{}", encoding="utf-8")
    assert service._preview_is_stale("20261203_10")


def test_codex_builder_environment_preserves_feature_analysis_roles():
    service = _load_service_module()
    environment = {
        "MAINFLOW_CONDITION_FEATURE_PROVIDER": "openai",
        "MAINFLOW_GENRE_FEATURE_PROVIDER": "local",
        "MAINFLOW_DESIGN_V2_PROVIDER": "local",
    }
    service._configure_game_builder_environment(
        environment,
        "codex_cli",
        model="gpt-6.1-sol",
        reasoning_effort="high",
        fast_mode=True,
    )
    assert environment["MAINFLOW_GAME_BUILDER"] == "codex_cli"
    assert environment["MAINFLOW_CONDITION_FEATURE_PROVIDER"] == "openai"
    assert environment["MAINFLOW_GENRE_FEATURE_PROVIDER"] == "local"
    assert environment["MAINFLOW_DESIGN_V2_PROVIDER"] == "deterministic"
    assert environment["MAINFLOW_BLUEPRINT_PROVIDER"] == "deterministic"
    assert environment["MAINFLOW_CODEX_STATIC_CHECKLISTS"] == "1"
    assert environment["MAINFLOW_CODEX_MODEL"] == "gpt-6.1-sol"
    assert environment["MAINFLOW_CODEX_REASONING_EFFORT"] == "high"
    assert environment["MAINFLOW_CODEX_SERVICE_TIER"] == "fast"


def test_claude_builder_environment_applies_model_and_effort():
    service = _load_service_module()
    environment = {
        "MAINFLOW_CONDITION_FEATURE_PROVIDER": "gemini",
        "MAINFLOW_GENRE_FEATURE_PROVIDER": "openai",
    }

    service._configure_game_builder_environment(
        environment,
        "claude_code",
        model="opus",
        reasoning_effort="xhigh",
    )

    assert environment["MAINFLOW_CLAUDE_MODEL"] == "opus"
    assert environment["MAINFLOW_CLAUDE_REASONING_EFFORT"] == "xhigh"
    assert environment["MAINFLOW_CONDITION_FEATURE_PROVIDER"] == "gemini"
    assert environment["MAINFLOW_GENRE_FEATURE_PROVIDER"] == "openai"


def test_codex_default_model_defers_to_cli_configuration():
    service = _load_service_module()
    environment = {"MAINFLOW_CODEX_MODEL": "gpt-5.6-luna"}

    service._configure_game_builder_environment(
        environment,
        "codex_cli",
        model="default",
        reasoning_effort="medium",
    )

    assert environment["MAINFLOW_CODEX_MODEL"] == ""


def test_workflow_summary_extracts_failed_stage_and_features(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    service = _load_service_module()
    workspace = tmp_path / "workspace"
    project_id = "20261103_02"
    validation_root = workspace / project_id / "validation"
    validation_root.mkdir(parents=True)
    monkeypatch.setattr(service, "WORKSPACE_ROOT", workspace.resolve())
    message = (
        "Required generated features did not pass validation after bounded repairs: "
        "generated_feature_03: ValueError: missing scene objects; "
        "generated_feature_05: ValueError: unsupported Unity API; "
        "generated_feature_06: StructuredOutputError: token limit"
    )
    (validation_root / "game_generation_failure.json").write_text(
        json.dumps(
            {
                "status": "failed",
                "stage": "design_game_logic",
                "message": message,
            }
        ),
        encoding="utf-8",
    )
    result_path = tmp_path / "workflow_result.json"
    result_path.write_text(
        json.dumps(
            {
                "project_id": project_id,
                "game_validation": {
                    "status": "failed",
                    "issues": [
                        {
                            "code": "GAME_GENERATION_FAILED",
                            "severity": "error",
                            "message": message,
                        }
                    ],
                },
                "visual_validation": {
                    "status": "failed",
                    "summary": "Visual validation requires passed game validation",
                },
            }
        ),
        encoding="utf-8",
    )

    summary = service._summarize_workflow_result(result_path, 1)

    assert summary["project_id"] == project_id
    assert summary["failure_stage"] == "design_game_logic"
    assert summary["failed_features"] == [
        "generated_feature_03",
        "generated_feature_05",
        "generated_feature_06",
    ]
    assert "final_state" not in summary["error_summary"]


def test_fast_track_summary_does_not_report_skipped_validation_as_failure(tmp_path: Path):
    service = _load_service_module()
    result_path = tmp_path / "workflow_result.json"
    result_path.write_text(
        json.dumps(
            {
                "mode": "fast-track",
                "status": "generated_unverified",
                "game_validation": {"status": "skipped"},
            }
        ),
        encoding="utf-8",
    )

    summary = service._summarize_workflow_result(result_path, 0)

    assert summary["status"] == "passed"
    assert summary["mode"] == "fast-track"
    assert summary["failure_stage"] is None
    assert summary["error_summary"] == ""


def test_fast_track_summary_reports_asset_validation_failure(tmp_path: Path):
    service = _load_service_module()
    result_path = tmp_path / "workflow_result.json"
    result_path.write_text(
        json.dumps(
            {
                "mode": "fast-track",
                "status": "failed",
                "game_validation": {"status": "skipped"},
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
            }
        ),
        encoding="utf-8",
    )

    summary = service._summarize_workflow_result(result_path, 1)

    assert summary["failure_stage"] == "image_validation"
    assert "missing sprite" in summary["error_summary"]
