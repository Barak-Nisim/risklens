import json
import logging

from fastapi.testclient import TestClient

from risklens.web import request_log
from risklens.web.app import app
from risklens.web.request_log import JsonFormatter, configure_logging

client = TestClient(app)


def _request_records(caplog):
    return [r for r in caplog.records if r.name == "risklens.web" and r.getMessage() == "request"]


def test_each_request_logs_one_structured_record(caplog):
    caplog.set_level(logging.INFO, logger="risklens.web")

    client.get("/how-it-works")

    (record,) = _request_records(caplog)
    assert record.levelno == logging.INFO
    assert record.fields["method"] == "GET"
    assert record.fields["path"] == "/how-it-works"
    assert record.fields["status"] == 200
    assert record.fields["duration_ms"] >= 0


def test_query_string_and_form_body_are_never_logged(caplog, monkeypatch, tmp_path):
    caplog.set_level(logging.DEBUG, logger="risklens.web")
    monkeypatch.setenv("RISKLENS_HISTORY_DIR", str(tmp_path / "history"))
    monkeypatch.setenv("RISKLENS_DECISIONS_DIR", str(tmp_path / "decisions"))

    client.get("/app?secret=hunter2")
    client.post("/assess", data={"org_name": "Very Private Org", "date": ""})

    logged = " ".join(JsonFormatter().format(r) for r in _request_records(caplog))
    assert "hunter2" not in logged
    assert "Very Private Org" not in logged
    assert '"path": "/assess"' in logged


def test_static_assets_log_at_debug_only(caplog):
    caplog.set_level(logging.INFO, logger="risklens.web")

    client.get("/static/style.css")

    assert _request_records(caplog) == []


def test_guard_rejections_are_logged_with_their_status(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="risklens.web")
    monkeypatch.setenv("RISKLENS_MAX_REQUEST_BYTES", "10")

    client.post("/simulate", data={"answers_yaml": "x" * 100})

    (record,) = _request_records(caplog)
    assert record.fields["status"] == 413


def test_json_formatter_emits_one_parseable_line_with_fields():
    record = logging.LogRecord("risklens.web", logging.INFO, __file__, 1, "request", None, None)
    record.fields = {"path": "/assess", "status": 200}

    line = JsonFormatter().format(record)

    assert "\n" not in line
    parsed = json.loads(line)
    assert parsed["event"] == "request"
    assert parsed["level"] == "INFO"
    assert parsed["path"] == "/assess"
    assert parsed["status"] == 200


def test_configure_logging_is_idempotent_and_reads_the_level(monkeypatch):
    root = logging.getLogger("risklens")
    saved = (root.level, list(root.handlers), root.propagate)
    try:
        monkeypatch.setenv("RISKLENS_LOG_LEVEL", "warning")
        configure_logging()
        configure_logging()

        marked = [h for h in root.handlers if getattr(h, request_log._HANDLER_MARKER, False)]
        assert len(marked) == 1
        assert root.level == logging.WARNING
    finally:
        root.setLevel(saved[0])
        root.handlers[:] = saved[1]
        root.propagate = saved[2]
