"""Local HTTP server joining the static UI to the read-only report API."""

from __future__ import annotations

import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .producer_demo import MAX_REQUEST_BYTES, VISITOR_TOKEN_HEADER, ProducerDemoApi
from .report_api import ReportApi, ReportSource


def create_server(
    source: ReportSource,
    *,
    host: str = "127.0.0.1",
    port: int = 4173,
    ui_dir: str | Path,
    producer_api: ProducerDemoApi | None = None,
) -> ThreadingHTTPServer:
    api = ReportApi(source)
    ui_root = Path(ui_dir).resolve()
    if not (ui_root / "index.html").is_file():
        raise FileNotFoundError(f"UI entry point not found: {ui_root / 'index.html'}")

    class DemoHandler(SimpleHTTPRequestHandler):
        def _api_response(self) -> bool:
            if not self.path.startswith("/api/"):
                return False
            if producer_api is not None and self.path.startswith("/api/demo/"):
                try:
                    declared_length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    declared_length = MAX_REQUEST_BYTES + 1
                body = (
                    self.rfile.read(min(max(declared_length, 0), MAX_REQUEST_BYTES + 1))
                    if self.command == "POST"
                    else b""
                )
                response = producer_api.handle(
                    self.command,
                    self.path,
                    body=body,
                    content_type=self.headers.get("Content-Type"),
                    declared_length=declared_length,
                    visitor_token=self.headers.get(VISITOR_TOKEN_HEADER),
                )
            else:
                response = api.handle(self.command, self.path)
            body = b"" if response.body is None else json.dumps(response.body).encode("utf-8")
            self.send_response(response.status)
            for key, value in response.headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return True

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
            if not self._api_response():
                super().do_GET()

        def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib handler API
            if not self._api_response():
                self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            if not self._api_response():
                self.send_error(405)

        def end_headers(self) -> None:
            if not self.path.startswith("/api/"):
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
            super().end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            # Keep the local command readable while retaining request method/path/status.
            super().log_message("demo " + format, *args)

    handler = partial(DemoHandler, directory=str(ui_root))
    return ThreadingHTTPServer((host, port), handler)
