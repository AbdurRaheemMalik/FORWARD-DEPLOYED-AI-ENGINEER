"""Exercise 3.3.1: every write changes the complaint and its history row together,
and a failure part-way leaves the database exactly as it was.

The failure is injected in HistoryRepository.add, which runs AFTER the complaint
UPDATE. If the UPDATE were committed on its own, the status would stay changed
and the rollback tests would fail.
"""
import pytest
from sqlalchemy import text

from src.data.history_repository import HistoryRepository
from tests.integration.conftest import count, status_of


def fail_history_insert(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("history insert failed")
    monkeypatch.setattr(HistoryRepository, "add", boom)


def test_status_and_history_are_written_together(db_conn, service):
    assert status_of(db_conn, "CMP001") == "Open"
    history_before = count(db_conn, "complaint_status_history", complaint_id="CMP001")

    result = service.change_status("CMP001", "In Review", "Starting the review.",
                                   role="Analyst", actor_id="EMP001")

    assert status_of(db_conn, "CMP001") == "In Review"
    assert count(db_conn, "complaint_status_history", complaint_id="CMP001") == history_before + 1
    new_row = count(db_conn, "complaint_status_history", complaint_id="CMP001",
                    old_status="Open", new_status="In Review", changed_by_role="Analyst")
    assert new_row == 1
    assert result["audit_event_id"].startswith("AUD-")


def test_change_status_rolls_back_when_history_fails(db_conn, service, monkeypatch):
    history_before = count(db_conn, "complaint_status_history")
    fail_history_insert(monkeypatch)

    with pytest.raises(RuntimeError):
        service.change_status("CMP001", "In Review", "Starting the review.",
                              role="Analyst", actor_id="EMP001")

    assert status_of(db_conn, "CMP001") == "Open"
    assert count(db_conn, "complaint_status_history") == history_before


def test_close_rolls_back_when_history_fails(db_conn, service, monkeypatch):
    assert status_of(db_conn, "CMP005") == "In Review"
    history_before = count(db_conn, "complaint_status_history")
    fail_history_insert(monkeypatch)

    with pytest.raises(RuntimeError):
        service.close("CMP005", role="Supervisor", actor_id="EMP002")

    assert status_of(db_conn, "CMP005") == "In Review"
    date_closed = db_conn.execute(
        text("SELECT date_closed FROM complaint WHERE complaint_id = 'CMP005'")).scalar_one()
    assert date_closed is None
    assert count(db_conn, "complaint_status_history") == history_before
