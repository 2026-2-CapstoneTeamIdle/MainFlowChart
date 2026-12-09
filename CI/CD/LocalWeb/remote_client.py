"""Serve LocalWeb through an SSH tunnel and keep playable client copies."""

from __future__ import annotations

import hashlib
import html
import http.client
import json
import mimetypes
import re
import shutil
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from host_folder_bridge import launch_unity_editor

ORIGIN = "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[3] / "workspace" / "client-results"
TUNNEL_PORT = 18000
SYNC_LOCK = threading.Lock()
HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


@contextmanager
def upstream(method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", TUNNEL_PORT, timeout=300)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        yield connection.getresponse()
    finally:
        connection.close()


def read_json(path):
    with upstream("GET", path) as response:
        if response.status != 200:
            raise RuntimeError(f"호스트 응답 오류 (HTTP {response.status})")
        return json.load(response)


def copy_files(files, destination, get_url):
    for name in files:
        parts = name.split("/")
        if any(
            part in {"", ".", ".."} or re.search(r'[\\:*?"<>|\x00-\x1f]', part) for part in parts
        ):
            raise ValueError("잘못된 결과 파일 경로입니다.")
        target = destination.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with upstream("GET", get_url(name)) as response:
            if response.status != 200:
                raise RuntimeError(f"파일 전송 실패 (HTTP {response.status}): {name}")
            with target.open("wb") as output:
                shutil.copyfileobj(response, output)


def sync_result(job_id, kind):
    job_url = f"/api/jobs/{job_id}"
    with SYNC_LOCK:
        job = read_json(job_url)
        project = job.get("project_id")
        if not isinstance(project, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", project):
            raise ValueError("내려받을 프로젝트가 없습니다.")
        if job["status"] not in {"completed", "failed"} or job["revision_status"] == "running":
            raise ValueError("호스트 작업이 완료된 뒤 결과를 받을 수 있습니다.")
        if kind == "webgl":
            if job["preview_status"] != "ready" or job["preview_stale"]:
                raise ValueError("최신 WebGL 빌드가 아직 준비되지 않았습니다.")
            manifest_url = f"/api/preview/{quote(project)}/files"
            files = read_json(manifest_url)["files"]
            version = files
        else:
            version = job.get("revision_messages", [])
        digest = hashlib.sha256(json.dumps(version, sort_keys=True).encode()).hexdigest()[:20]
        parent = ROOT / job_id / kind
        destination = parent / digest
        if destination.is_dir():
            return destination
        parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=parent, prefix=".download-"))
        try:
            if kind == "webgl":
                copy_files(files, staging, lambda name: f"/preview/{quote(project)}/{quote(name)}")
                if (
                    read_json(manifest_url)["files"] != files
                    or not (staging / "index.html").is_file()
                ):
                    raise RuntimeError("전송 중 WebGL 빌드가 변경됐습니다. 다시 시도하세요.")
            else:
                manifest = read_json(job_url + "/project-files")
                snapshot = manifest["snapshot"]
                try:
                    copy_files(
                        manifest["files"],
                        staging,
                        lambda name: (
                            job_url
                            + "/project-file?"
                            + urlencode({"path": name, "snapshot": snapshot})
                        ),
                    )
                finally:
                    with upstream("DELETE", job_url + "/project-files/" + quote(snapshot)):
                        pass
                if not (staging / "ProjectSettings" / "ProjectVersion.txt").is_file():
                    raise RuntimeError("완전한 Unity 프로젝트를 받지 못했습니다.")
            staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return destination


class ClientHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def send_bytes(self, data, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_json(self, data, status=200):
        self.send_bytes(json.dumps(data).encode(), "application/json", status)

    def dispatch(self):
        if self.headers.get("Host") != urlsplit(ORIGIN).netloc:
            self.send_json({"detail": "LocalWeb은 " + ORIGIN + "에서 열어 주세요."}, 403)
            return
        if self.command not in {"GET", "HEAD"} and self.headers.get("Origin") != ORIGIN:
            self.send_json({"detail": "LocalWeb 화면에서 요청해 주세요."}, 403)
            return
        path = urlsplit(self.path).path
        try:
            if path == "/static/client-mode.js":
                self.send_bytes(b"window.mainflowRemoteClient = true;", "text/javascript")
            elif path == "/client-results/":
                self.list_results()
            elif path.startswith("/client-results/"):
                self.serve_preview(path)
            elif path.startswith("/client-api/"):
                self.client_action(path)
            else:
                self.proxy()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, ValueError, RuntimeError, http.client.HTTPException) as error:
            self.send_json({"detail": str(error) or "호스트 연결에 실패했습니다."}, 502)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = dispatch

    def proxy(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 32 * 1024 * 1024 or self.headers.get("Transfer-Encoding"):
            self.send_json({"detail": "지원하지 않는 요청 본문입니다."}, 413)
            self.close_connection = True
            return
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_HEADERS | {"host", "content-length", "accept-encoding"}
        }
        body = self.rfile.read(length) if length else None
        with upstream(self.command, self.path, body, headers) as response:
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in HOP_HEADERS:
                    self.send_header(key, value)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if self.command != "HEAD":
                shutil.copyfileobj(response, self.wfile)

    def client_action(self, path):
        self.close_connection = True
        match = re.fullmatch(r"/client-api/([a-f0-9]{32})/(unity|webgl|editor|folder)", path)
        if self.command != "POST" or not match:
            self.send_json({"detail": "지원하지 않는 클라이언트 작업입니다."}, 404)
            return
        job_id, action = match.groups()
        destination = sync_result(job_id, "webgl" if action == "webgl" else "unity")
        if action == "editor":
            launch_unity_editor(destination)
        elif action == "folder":
            subprocess.Popen(["explorer.exe", str(destination)])
        url = f"/client-results/{job_id}/{destination.name}/" if action == "webgl" else None
        self.send_json({"url": url, "directory": str(destination)})

    def list_results(self):
        links = []
        for index in sorted(ROOT.glob("*/webgl/*/index.html")):
            job, _, version, _ = index.relative_to(ROOT).parts
            if version.startswith("."):
                continue
            href = f"/client-results/{quote(job)}/{quote(version)}/"
            links.append(f'<li><a href="{href}">{html.escape(job + " / " + version)}</a></li>')
        page = '<!doctype html><meta charset="utf-8"><title>LocalWeb Preview</title><h1>저장된 미리보기</h1>'
        self.send_bytes(
            (page + "<ul>" + "".join(links) + "</ul>").encode(), "text/html; charset=utf-8"
        )

    def serve_preview(self, path):
        match = re.fullmatch(r"/client-results/([a-f0-9]{32})/([a-f0-9]{20})/(.*)", path)
        if self.command not in {"GET", "HEAD"} or not match:
            self.send_json({"detail": "Preview를 찾을 수 없습니다."}, 404)
            return
        job_id, version, asset = match.groups()
        folder = (ROOT / job_id / "webgl" / version).resolve()
        target = (folder / (unquote(asset) or "index.html")).resolve()
        if (
            not folder.is_relative_to(ROOT.resolve())
            or not target.is_relative_to(folder)
            or not target.is_file()
        ):
            self.send_json({"detail": "Preview 파일을 찾을 수 없습니다."}, 404)
            return
        with target.open("rb") as content:
            self.send_response(200)
            mime = (
                "application/wasm"
                if target.suffix == ".wasm"
                else mimetypes.guess_type(target.name)[0]
            )
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(target.stat().st_size))
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(content, self.wfile)


if __name__ == "__main__":
    print(f"LocalWeb client: {ORIGIN} (SSH tunnel: 127.0.0.1:{TUNNEL_PORT})", flush=True)
    with ThreadingHTTPServer(("127.0.0.1", 8000), ClientHandler) as server:
        server.serve_forever()
