"""Loopback owner workbench. Browser capability stays in the URL fragment."""

import hmac
import json
import os
import webbrowser
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from contextlib import contextmanager
import hashlib
from pathlib import Path
from types import SimpleNamespace

from . import commands, workflows
from .common import uid
from .inputs import chunks, read_input, MAX_BYTES
from .store import Store


def action(s, data):
    op = data["op"]
    if op == "edit_preview":
        return workflows.edit_preview(s, data["run"], data["digest"], data["content"])
    if op == "withdraw_remote":
        from .delivery import preview_withdrawal

        return preview_withdrawal(s, data["run"])
    if op == "withdraw":
        from .compensation import preview

        return preview(s, data["run"])
    if op == "notice":
        return workflows.notification(s)
    if op == "notices":
        if data["value"] not in ("on", "off"):
            raise ValueError("invalid notification setting")
        s.setting_set("notices", data["value"])
        return {"notices": data["value"]}
    if op == "state":
        return {
            "sources": s.sources(),
            "notices": s.setting("notices", "off"),
            "workspace": s.directory.name,
            "runs": workflows.runs(s),
            "destination": s.setting("dav", ""),
            "suggestions": workflows.suggestions(s),
            "learning": s.setting("learning", "off"),
            "capture": s.setting("capture", "on"),
        }
    if op == "search":
        return s.search(data["query"])
    if op == "evidence":
        return s.evidence(data["citation"])
    if op == "note":
        if s.setting("capture", "on") != "on":
            raise ValueError("imports paused")
        return s.ingest(
            data["name"],
            list(chunks(data["text"], "note")),
            uid(),
            bool(data.get("agent")),
            "note",
        )
    if op == "approve":
        return workflows.approve(s, data["run"], data["digest"])
    if op == "delete":
        return s.delete(data["source"])
    if op in (
        "preview",
        "show",
        "cancel",
        "dismiss",
        "correct",
        "grant",
        "learning",
        "imports",
    ):
        return commands.dispatch(s, SimpleNamespace(**data, cmd=op))
    raise ValueError("unknown action")


@contextmanager
def request_store(s):
    store = Store(s.directory.parent, s.directory.name)
    try:
        yield store
    finally:
        store.db.close()


def serve(s, port=0, public_origin=None, verifier=None, listen="127.0.0.1"):
    if listen != "127.0.0.1" and not (public_origin and verifier):
        raise ValueError("a public listener requires authenticated hosted review")
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        timeout = 20

        def log_message(self, *args):
            pass

        def send_body(self, status, mime, body):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authenticated(self):
            if self.headers.get("Host") != authority:
                return False
            return (
                verifier is None
                or verifier.validate(self.headers.get("X-Forwarded-Access-Token", ""))
                is not None
            )

        def do_GET(self):
            if not self.authenticated():
                return self.send_error(403)
            if self.path == "/session" and verifier is not None:
                return self.send_body(
                    200, "application/json", json.dumps({"capability": token}).encode()
                )
            pages = {
                "/": ("review.html", "text/html; charset=utf-8"),
                "/app.js": ("review.js", "text/javascript"),
                "/app.css": ("review.css", "text/css"),
            }
            if self.headers.get("Host") != authority or self.path not in pages:
                return self.send_error(404)
            name, mime = pages[self.path]
            self.send_body(200, mime, Path(__file__).with_name(name).read_bytes())

        def do_POST(self):
            if (
                not self.authenticated()
                or self.headers.get("Origin") != base
                or self.path not in ("/api", "/upload")
                or not hmac.compare_digest(
                    self.headers.get("X-Taset-Review", ""), token
                )
            ):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= (MAX_BYTES if self.path == "/upload" else 1_000_000):
                    raise ValueError("request size out of range")
                payload = self.rfile.read(size)
                if len(payload) != size:
                    raise ValueError("incomplete upload")
                with request_store(s) as current:
                    if self.path == "/upload":
                        if current.setting("capture", "on") != "on":
                            raise ValueError("imports paused")
                        filename = Path(
                            unquote(self.headers.get("X-Filename", ""))
                        ).name
                        if filename in ("", ".", "..") or len(filename.encode()) > 255:
                            raise ValueError("invalid file name")
                        with TemporaryDirectory(prefix="taset-import-") as tmp:
                            path = Path(tmp) / filename
                            path.write_bytes(payload)
                            _, kind, spans = read_input(path)
                        result = current.ingest(
                            filename,
                            spans,
                            "upload:" + hashlib.sha256(payload).hexdigest(),
                            self.headers.get("X-Agent-Grant") == "yes",
                            kind,
                        )
                    else:
                        data = json.loads(payload)
                        result = action(current, data)
                        if data.get("op") == "state":
                            result["location"] = "hosted" if public_origin else "local"
                self.send_body(200, "application/json", json.dumps(result).encode())
            except (
                ValueError,
                KeyError,
                TypeError,
                OSError,
                sqlite3.Error,
                AttributeError,
            ) as exc:
                self.send_body(
                    400, "application/json", json.dumps({"error": str(exc)}).encode()
                )

    with ThreadingHTTPServer((listen, port), Handler) as http:
        authority = f"127.0.0.1:{http.server_port}"
        base = public_origin or f"http://{authority}"
        if public_origin:
            authority = urlsplit(public_origin).netloc
        url = f"{base}/#{token}"
        if public_origin:
            print(
                f"Private workbench {public_origin} via backend port {http.server_port}",
                flush=True,
            )
        elif os.environ.get("TASET_OPEN_BROWSER") == "1" and webbrowser.open(url):
            print(
                "Taset Neo is open in your browser. Press Ctrl-C here to close the workspace.",
                flush=True,
            )
        else:
            print(f"Open {url}", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
