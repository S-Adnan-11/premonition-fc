"""Loopback preview of an immutable, verified public inventory."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .core import HEADERS, ReleaseError, cache_control, checked_path, verify_package


def preview_server(package, port=8765):
    root = checked_path(package)
    manifest = verify_package(root)
    # Read once so later local mutation cannot replace verified bytes through the preview.
    files = {item["path"]: ((root/"public"/item["path"]).read_bytes(), item["content_type"])
             for item in manifest["files"]}
    if not 0 <= port <= 65535:
        raise ReleaseError("Invalid loopback port")

    class Handler(BaseHTTPRequestHandler):
        server_version = "PremonitionLocal"
        sys_version = ""

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.respond(False)

        def do_HEAD(self):
            self.respond(True)

        def respond(self, head):
            host = self.headers.get("Host", "")
            allowed = {"127.0.0.1", "localhost"}
            if host.split(":", 1)[0].lower() not in allowed:
                self.send_error(403, "Loopback host required")
                return
            parsed = urlsplit(self.path)
            name = unquote(parsed.path)
            if parsed.scheme or parsed.netloc or "\\" in name or "%" in name or any(p in (".", "..") for p in name.split("/")):
                self.send_error(404)
                return
            name = name.lstrip("/") or "index.html"
            if name not in files:
                self.send_error(404)
                return
            data, mime = files[name]
            self.send_response(200)
            self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") or mime in ("application/javascript", "image/svg+xml") else ""))
            for key, value in HEADERS.items():
                self.send_header(key, value)
            self.send_header("Cache-Control", cache_control(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", '"' + hashlib.sha256(data).hexdigest() + '"')
            self.end_headers()
            if not head:
                self.wfile.write(data)

        def send_error(self, code, message=None, explain=None):
            body, mime = files["404.html"] if code == 404 and "404.html" in files else (b"Preview request unavailable.\n", "text/plain")
            self.send_response(code)
            for key, value in HEADERS.items():
                self.send_header(key, value)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
