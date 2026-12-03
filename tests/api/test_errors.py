"""Exercise 3.3.2: every failure returns the contract error envelope with a correlation id,
and every request writes one JSON log line with no personal data.
"""
import json
import logging
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from src.api.main import create_app
from src.logging_config import LOGGER_NAME, SAFE_FIELDS, JsonFormatter
from tests.api.conftest import ANALYST, SUPERVISOR

ENVELOPE_KEYS = {"code", "message", "correlation_id", "retryable"}
GENERATED_ID = re.compile(r"^corr-[0-9a-f]{12}$")
CLOSE_BODY = {"resolution": {"outcome": "upheld", "summary": "Refunded the disputed payment."},
              "communication_date": "2026-09-01", "evidence_refs": ["CMP002"]}


def error_of(response, status, code):
    """Check the envelope shape and return error{}."""
    assert response.status_code == status
    body = response.json()
    assert list(body) == ["error"]
    error = body["error"]
    assert ENVELOPE_KEYS <= set(error) <= ENVELOPE_KEYS | {"details"}
    assert error["code"] == code
    assert error["correlation_id"] == response.headers["X-Correlation-Id"]
    return error


class Exploding:
    """A service whose every call raises `exc` (for the 500 and 503 rows)."""

    def __init__(self, exc):
        self.exc = exc

    def __getattr__(self, name):
        def boom(*args, **kwargs):
            raise self.exc
        return boom


def client_raising(exc):
    return TestClient(create_app(db=object(), service=Exploding(exc)))


def request_lines(caplog):
    return [r for r in caplog.records if r.name == LOGGER_NAME and r.getMessage() == "request"]


# ---------- one test per row of the Error Codes table ----------

def test_401_missing_actor_header(client):
    error = error_of(client.get("/customers/CUS001"), 401, "UNAUTHENTICATED")
    assert error["retryable"] is False


def test_403_analyst_cannot_close(client):
    error_of(client.post("/complaints/CMP002/close", headers=ANALYST, json=CLOSE_BODY),
             403, "FORBIDDEN_ROLE")


def test_404_unknown_customer(client):
    error = error_of(client.get("/customers/CUS999", headers=ANALYST), 404, "NOT_FOUND")
    assert error["message"] == "Customer CUS999 not found."


def test_404_unknown_route(client):
    error_of(client.get("/nope"), 404, "NOT_FOUND")


def test_405_wrong_method_on_existing_path(client):
    error = error_of(client.delete("/customers/CUS001", headers=ANALYST), 405, "METHOD_NOT_ALLOWED")
    assert error["retryable"] is False


def test_409_invalid_transition(client):
    error_of(client.patch("/complaints/CMP004/status", headers=ANALYST,
                          json={"target_status": "In Review", "reason": "Reopen it please."}),
             409, "INVALID_TRANSITION")


def test_409_approval_required_above_1000(client):
    body = {**CLOSE_BODY, "resolution": {**CLOSE_BODY["resolution"], "compensation_cad": "1000.01"}}
    error_of(client.post("/complaints/CMP002/close", headers=SUPERVISOR, json=body),
             409, "APPROVAL_REQUIRED")


def test_422_bad_path_id_names_the_field(client):
    error = error_of(client.get("/customers/9999", headers=ANALYST), 422, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "customer_id"
    assert error["details"][0]["issue"]


def test_422_extra_body_field_is_named(client):
    error = error_of(client.patch("/complaints/CMP001/status", headers=ANALYST,
                                  json={"target_status": "In Review", "reason": "Starting it.",
                                        "note": "x"}),
                     422, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "note"


def test_422_broken_json_names_the_body(client):
    error = error_of(client.patch("/complaints/CMP001/status",
                                  headers={**ANALYST, "Content-Type": "application/json"},
                                  content=b'{"target_status": '),
                     422, "VALIDATION_ERROR")
    assert error["details"][0]["field"] == "body"


def test_503_database_unavailable_is_retryable():
    client = client_raising(OperationalError("SELECT secret FROM complaint", {}, Exception("down")))
    error = error_of(client.get("/customers/CUS001", headers=ANALYST), 503, "DEPENDENCY_UNAVAILABLE")
    assert error["message"] == "Complaint database unavailable."
    assert error["retryable"] is True
    assert "SELECT" not in json.dumps(error)


def test_500_unexpected_error_hides_the_exception():
    client = client_raising(RuntimeError("Traceback: SELECT * FROM customer WHERE first_name='Taylor'"))
    response = client.get("/customers/CUS001", headers=ANALYST)
    error = error_of(response, 500, "INTERNAL_ERROR")
    assert error["message"] == "Unexpected error. Quote the correlation ID when reporting it."
    assert error["retryable"] is False
    assert "Traceback" not in response.text and "SELECT" not in response.text


# ---------- correlation id ----------

def test_incoming_correlation_id_is_echoed(client):
    response = client.get("/customers/CUS999", headers={**ANALYST, "X-Correlation-Id": "corr-demo-1"})
    assert response.headers["X-Correlation-Id"] == "corr-demo-1"
    assert response.json()["error"]["correlation_id"] == "corr-demo-1"


def test_correlation_id_is_generated_when_missing(client):
    response = client.get("/customers/CUS001", headers=ANALYST)
    assert response.status_code == 200
    assert GENERATED_ID.match(response.headers["X-Correlation-Id"])


@pytest.mark.parametrize("bad", ["", "x" * 65])
def test_correlation_id_outside_1_to_64_chars_is_replaced(client, bad):
    response = client.get("/customers/CUS001", headers={**ANALYST, "X-Correlation-Id": bad})
    assert GENERATED_ID.match(response.headers["X-Correlation-Id"])


# ---------- logging ----------

def test_one_log_line_per_request_with_only_safe_fields(client, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    client.get("/customers/CUS999", headers={**ANALYST, "X-Correlation-Id": "corr-demo-1"})
    [record] = request_lines(caplog)
    line = json.loads(JsonFormatter().format(record))
    assert set(line) == {"ts", "level", "event", *SAFE_FIELDS}
    assert line["correlation_id"] == "corr-demo-1"
    assert (line["method"], line["path"], line["status"]) == ("GET", "/customers/CUS999", 404)
    assert line["error_code"] == "NOT_FOUND"
    assert line["duration_ms"] == round(line["duration_ms"], 1)


def test_log_line_has_no_personal_data(client, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    client.get("/customers/CUS001", headers=ANALYST)   # the response contains Taylor Wilson
    [record] = request_lines(caplog)
    text = JsonFormatter().format(record)
    assert "error_code" not in json.loads(text)          # success: no error code
    for leak in ("Taylor", "Wilson", "@"):
        assert leak not in text


def test_unexpected_error_logs_the_type_but_not_the_text(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    client_raising(RuntimeError("first_name='Taylor'")).get("/customers/CUS001", headers=ANALYST)
    logged = "\n".join(JsonFormatter().format(r) for r in caplog.records if r.name == LOGGER_NAME)
    assert "RuntimeError" in logged
    assert "Taylor" not in logged
    [record] = request_lines(caplog)
    assert (record.status, record.error_code) == (500, "INTERNAL_ERROR")
