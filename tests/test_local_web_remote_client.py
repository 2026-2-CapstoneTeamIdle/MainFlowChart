import http.client
import json
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CI/CD/LocalWeb"))
import remote_client

JOB = "a" * 32
PROJECT = "20261209_01"
JOB_PATH = f"/api/jobs/{JOB}"


class HostHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == JOB_PATH:
            self.reply(
                {
                    "project_id": PROJECT,
                    "status": "completed",
                    "revision_status": "idle",
                    "preview_status": "ready",
                    "preview_stale": False,
                }
            )
        elif self.path == JOB_PATH + "/project-files":
            self.reply({"files": ["ProjectSettings/ProjectVersion.txt"], "snapshot": "export"})
        elif self.path.startswith(JOB_PATH + "/project-file?"):
            self.reply(b"m_EditorVersion: 6000.0.71f1")
        elif self.path == f"/api/preview/{PROJECT}/files":
            self.reply({"files": ["index.html", "Build/player.wasm"]})
        elif self.path == f"/preview/{PROJECT}/index.html":
            self.reply(b"<html>Preview</html>")
        elif self.path == f"/preview/{PROJECT}/Build/player.wasm":
            self.reply(b"\x00asm")
        else:
            self.send_error(404)

    def do_DELETE(self):
        if self.path == JOB_PATH + "/project-files/export":
            self.server.released = True
            self.reply(b"")
        else:
            self.send_error(404)

    def reply(self, payload):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def serve(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class RemoteClientTests(unittest.TestCase):
    def test_downloads_both_results_and_serves_webgl_offline(self):
        with tempfile.TemporaryDirectory() as tmp, serve(remote_client.ClientHandler) as client:
            port = client.server_port
            origin = f"http://127.0.0.1:{port}"

            def request(method, path, headers=None):
                with_connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    with_connection.request(method, path, headers=headers or {})
                    response = with_connection.getresponse()
                    return response.status, response.getheader("Content-Type"), response.read()
                finally:
                    with_connection.close()

            with patch.multiple(remote_client, ROOT=Path(tmp), ORIGIN=origin):
                with (
                    serve(HostHandler) as host,
                    patch.object(remote_client, "TUNNEL_PORT", host.server_port),
                ):
                    self.assertEqual(request("GET", JOB_PATH)[0], 200)
                    self.assertEqual(request("POST", f"/client-api/{JOB}/unity")[0], 403)
                    status, _, payload = request(
                        "POST", f"/client-api/{JOB}/unity", {"Origin": origin}
                    )
                    self.assertEqual(status, 200)
                    directory = Path(json.loads(payload)["directory"])
                    self.assertTrue((directory / "ProjectSettings/ProjectVersion.txt").is_file())
                    self.assertTrue(host.released)
                    status, _, payload = request(
                        "POST", f"/client-api/{JOB}/webgl", {"Origin": origin}
                    )
                    self.assertEqual(status, 200)
                    url = json.loads(payload)["url"]
                self.assertEqual(request("GET", url)[0], 200)
                self.assertEqual(
                    request("GET", url + "Build/player.wasm"), (200, "application/wasm", b"\x00asm")
                )
                self.assertEqual(request("GET", url + "%2e%2e/secret")[0], 404)
                self.assertIn(url.encode(), request("GET", "/client-results/")[2])
