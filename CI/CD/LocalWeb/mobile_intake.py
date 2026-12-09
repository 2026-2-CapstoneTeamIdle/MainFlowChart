"""Bridge the local workspace to the public mobile submission form."""

import io
import json
import os
import re
import tempfile
import threading
import time
from typing import TYPE_CHECKING
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps
from pydantic import BaseModel

if TYPE_CHECKING:
    from service import WorkflowJob

router = APIRouter(prefix="/api/mobile-intake")
ROOT = Path(
    os.environ.get("MAINFLOW_WORKSPACE") or Path(__file__).resolve().parents[3] / "workspace"
)
PHOTO_ROOT = ROOT / ".mobile-intake"
MAX_BYTES = 10 * 1024 * 1024
REQUEST_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
PHOTO_TYPES = {"image/png": ("png", "PNG"), "image/jpeg": ("jpg", "JPEG")}


class Receipt(BaseModel):
    id: str


def _config():
    url = os.environ.get("MAINFLOW_MOBILE_INTAKE_URL", "").strip().rstrip("/")
    submit = os.environ.get("MOBILE_INTAKE_SUBMIT_TOKEN", "").strip()
    desktop = os.environ.get("MOBILE_INTAKE_DESKTOP_TOKEN", "").strip()
    parsed = urlsplit(url)
    enabled = (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
        and parsed.path == ""
        and min(len(submit), len(desktop)) >= 24
        and submit != desktop
    )
    return url, submit, desktop, enabled


def _cloud(action, payload):
    url, _, token, enabled = _config()
    if not enabled:
        raise HTTPException(503, "모바일 접수 주소와 토큰을 설정해 주세요.")
    request = Request(
        f"{url}/api/intake?action={action}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except (OSError, ValueError) as error:
        raise HTTPException(
            502, "모바일 접수 서버에 연결하지 못했습니다. 배포 주소와 수신 토큰을 확인해 주세요."
        ) from error


_watchers: dict[str, threading.Event] = {}
_watchers_lock = threading.Lock()
_TERMINAL = {"completed", "failed", "cancelled"}


def watch_mobile_job(request_id: str, job: "WorkflowJob") -> None:
    """Forward only coarse job progress to the request's mobile receipt."""
    if not _config()[-1]:
        return
    stop = threading.Event()
    with _watchers_lock:
        previous = _watchers.get(request_id)
        if previous:
            previous.set()
        _watchers[request_id] = stop

    def publish():
        last = None
        terminal_since = None
        try:
            while not stop.is_set():
                with job.lock:
                    status = job.status
                    percent = min(99, max(1, job.progress_percent))
                if status in _TERMINAL:
                    terminal_since = terminal_since or time.monotonic()
                    if time.monotonic() - terminal_since > 60:
                        break
                progress = {
                    "status": status,
                    "percent": 100 if status == "completed" else percent,
                }
                if progress != last:
                    try:
                        _cloud("progress", {"id": request_id, **progress})
                    except HTTPException:
                        if stop.wait(5):
                            break
                        continue
                    last = progress
                if status in _TERMINAL or stop.wait(3):
                    break
        finally:
            with _watchers_lock:
                if _watchers.get(request_id) is stop:
                    _watchers.pop(request_id)

    threading.Thread(target=publish, name="mobile-job-progress", daemon=True).start()


def _photo_path(request_id, media_type):
    if (
        not isinstance(request_id, str)
        or not REQUEST_ID.fullmatch(request_id)
        or media_type not in PHOTO_TYPES
    ):
        raise HTTPException(404, "참고 사진을 찾지 못했습니다.")
    suffix, _ = PHOTO_TYPES[media_type]
    return PHOTO_ROOT / f"{request_id}.{suffix}"


def _cache_photo(row):
    media_type = row["photo_type"]
    path = _photo_path(row["id"], media_type)
    if path.is_file():
        return
    url = row.get("photo_url", "")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.path.startswith("/storage/v1/object/sign/"):
        raise ValueError("Signed photo URL missing")
    with urlopen(url, timeout=15) as response:
        data = response.read(MAX_BYTES + 1)
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Invalid photo size")
    with Image.open(io.BytesIO(data)) as photo:
        if media_type == "image/jpeg" and photo.format == "MPO":
            # Some phones upload multi-picture JPEG as image/jpeg. Use its primary frame.
            photo.seek(0)
            photo.draft("RGB", (3072, 3072))
            frame = ImageOps.exif_transpose(photo).convert("RGB")
            frame.thumbnail((3072, 3072))
            normalized = io.BytesIO()
            frame.save(normalized, format="JPEG", quality=92)
            data = normalized.getvalue()
            if len(data) > MAX_BYTES:
                raise ValueError("Normalized photo exceeds the size limit")
        else:
            if photo.format != PHOTO_TYPES[media_type][1]:
                raise ValueError("Invalid photo format")
            photo.verify()
    PHOTO_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=PHOTO_ROOT, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@router.get("/config")
def mobile_config():
    url, submit, _, enabled = _config()
    return {"enabled": enabled, "url": f"{url}/#{urlencode({'key': submit})}" if enabled else None}


@router.get("/qr")
def mobile_qr():
    config = mobile_config()
    if not config["enabled"]:
        raise HTTPException(503, "모바일 접수 주소와 토큰을 설정해 주세요.")
    import qrcode

    image = qrcode.make(config["url"])
    output = io.BytesIO()
    image.save(output, format="PNG")
    return Response(
        output.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"}
    )


@router.get("/requests")
def mobile_requests():
    incoming = _cloud("list", {})["requests"]
    requests = []
    unavailable = 0
    for row in incoming:
        request_id = row["id"]
        if not REQUEST_ID.fullmatch(request_id):
            continue
        image_type = row["photo_type"]
        if image_type:
            try:
                _cache_photo(row)
            except (OSError, ValueError, URLError, Image.DecompressionBombError, HTTPException):
                unavailable += 1
                continue
        requests.append(
            {
                "id": request_id,
                "draft": row["draft"],
                "photo_type": image_type,
            }
        )
    return {"requests": requests, "unavailable": unavailable}


@router.post("/receipt", status_code=204)
def receipt(data: Receipt):
    if not REQUEST_ID.fullmatch(data.id):
        raise HTTPException(400, "요청 ID가 올바르지 않습니다.")
    _cloud("ack", {"id": data.id})


@router.get("/photo/{request_id}")
def reference_photo(request_id: str, media_type: str):
    path = _photo_path(request_id, media_type)
    if not path.is_file():
        raise HTTPException(404, "참고 사진을 찾지 못했습니다.")
    return FileResponse(
        path,
        media_type=media_type,
        filename=f"mobile-reference.{path.suffix.lstrip('.')}",
        content_disposition_type="inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )
