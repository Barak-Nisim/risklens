"""Structured request logging for the web UI: one JSON line per request.

Local-only by design -- records go to stderr through the standard `logging`
module and nowhere else; there is no external telemetry, and nothing here
opens a network connection. Each line carries the method, the path, the
response status, the duration in milliseconds and the client address. The
query string and the request body are never logged: a submitted assessment
is real security-posture data, so the log says that `/assess` was called and
how it went, not what was in it.

Static assets log at DEBUG so a page load doesn't bury the form submissions
in stylesheet and font lines; everything else logs at INFO, a 5xx at ERROR,
and an exception escaping the app is logged with status 500 before it
propagates.

`risklens serve` turns this on by setting `RISKLENS_JSON_LOGS=1` before
starting uvicorn (an env var rather than a direct call, so it also reaches the
worker process `--reload` spawns), and `web/app.py` calls
`configure_logging()` at import when it sees it. That reads the level from
`RISKLENS_LOG_LEVEL` (default INFO) and attaches a JSON handler to the
`risklens` logger once, so calling it twice doesn't double every line. The
middleware itself only ever calls `logger.log()`, so under the test suite
(where nothing is configured) records reach pytest's `caplog` like any other.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("risklens.web")

_HANDLER_MARKER = "_risklens_json_handler"


class JsonFormatter(logging.Formatter):
    """Renders a record as one JSON object per line. Any mapping passed as
    `extra={"fields": {...}}` is merged into the top level."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": dt.datetime.fromtimestamp(record.created, tz=dt.UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging() -> None:
    level_name = os.environ.get("RISKLENS_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, None)
    if not isinstance(level, int):
        level = logging.INFO

    root = logging.getLogger("risklens")
    root.setLevel(level)
    if not any(getattr(h, _HANDLER_MARKER, False) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        setattr(handler, _HANDLER_MARKER, True)
        root.addHandler(handler)
    root.propagate = False


def _client(scope: Scope) -> str | None:
    client = scope.get("client")
    return client[0] if client else None


def _level_for(path: str, status: int) -> int:
    if status >= 500:
        return logging.ERROR
    if path.startswith("/static/"):
        return logging.DEBUG
    return logging.INFO


class RequestLogMiddleware:
    """Pure ASGI, like RequestGuardMiddleware, so it sees the real status of
    every response -- including the guard's own 413s and 429s when it is the
    outer layer -- without buffering anything."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            self._log(scope, 500, started, exc_info=True)
            raise
        self._log(scope, status, started)

    @staticmethod
    def _log(scope: Scope, status: int, started: float, exc_info: bool = False) -> None:
        path = scope.get("path", "")
        logger.log(
            _level_for(path, status),
            "request",
            exc_info=exc_info,
            extra={
                "fields": {
                    "method": scope.get("method"),
                    "path": path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "client": _client(scope),
                }
            },
        )
