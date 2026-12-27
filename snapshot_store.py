"""Single encrypted SQLite snapshot slot on the existing Railway volume."""

import hashlib
import hmac
import os
import tempfile
import threading
from pathlib import Path

from flask import Response, abort, request

LOCK = threading.Lock()
LIMIT = 12 * 1024 * 1024


def digest(data):
    return '"' + hashlib.sha256(data).hexdigest() + '"'


def install(app):
    @app.route("/internal/rewired-state", methods=["GET", "PUT"])
    def state():
        key = os.getenv("GAME_FEED_TOKEN", "").strip().encode()
        expected = hmac.digest(key, b"rewired-storage-v1", "sha256").hex()
        if len(key) < 32 or not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(),
            ("Bearer " + expected).encode(),
        ):
            abort(403)
        volume = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "/data"))
        if not os.path.ismount(volume) or volume == Path("/"):
            abort(503)
        folder = volume / "rewired-state"
        folder.mkdir(mode=0o700, exist_ok=True)
        current = folder / "state.enc"
        previous = folder / "previous.enc"
        body = None
        if request.method == "PUT":
            if not request.content_length or request.content_length > LIMIT:
                abort(413)
            body = request.get_data(cache=False)
            if not body.startswith(b"gAAAA") or len(body) != request.content_length:
                abort(400)
        # Games runs one threaded Gunicorn worker on a single attached volume.
        with LOCK:
            old = current.read_bytes() if current.exists() else None
            etag = digest(old) if old else None
            if body is None:
                if not old:
                    abort(404)
                return Response(
                    old,
                    mimetype="application/octet-stream",
                    headers={"ETag": etag, "Cache-Control": "private, no-store"},
                )
            if old == body:
                return "", 204, {"ETag": etag}
            if old is None:
                if request.headers.get("If-None-Match") != "*":
                    abort(412)
            elif request.headers.get("If-Match") != etag:
                abort(412)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
                if old:
                    previous.unlink(missing_ok=True)
                    os.link(current, previous)
                os.replace(temp, current)
                if os.name == "posix":
                    fd = os.open(folder, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            finally:
                if temp:
                    temp.unlink(missing_ok=True)
            return "", 204, {"ETag": digest(body)}
