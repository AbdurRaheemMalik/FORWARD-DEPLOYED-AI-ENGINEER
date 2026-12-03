"""Exercise 3.4.1: every status pair for both roles, and the /close boundary.

The expected grid comes from contract v2.2.0 (info.description, T-008 transition
table), NOT from src/domain/models.py, so the test can disagree with the code.
No database: the real ComplaintService runs over the fakes from 3.1.2.
"""
from decimal import Decimal
from itertools import permutations

import pytest

from src.domain.errors import ApprovalRequired, ForbiddenRole, InvalidTransition
from src.services.complaint_service import ComplaintService
from tests.fakes import FakeDB, FakeStore, fake_repositories

STATUSES = ["Open", "In Review", "Pending Approval", "Escalated", "Closed"]

# Contract T-008: "update_complaint_status allows only these transitions"
ALLOWED = {
    ("Open", "In Review", "Analyst"), ("Open", "In Review", "Supervisor"),
    ("In Review", "Escalated", "Analyst"), ("In Review", "Escalated", "Supervisor"),
    ("Escalated", "In Review", "Supervisor"),
}
# The transition exists, but only for Supervisor.
WRONG_ROLE = {("Escalated", "In Review", "Analyst")}

CELLS = [(a, b, role) for a, b in permutations(STATUSES, 2) for role in ("Analyst", "Supervisor")]

COMPLAINT = "CMP001"   # our ID format (the brief's CP00001)
CLOSE_BODY = dict(role="Supervisor", actor_id="EMP002")


def make_service(status):
    store = FakeStore.sample()
    store.complaints[COMPLAINT]["status"] = status
    return ComplaintService(FakeDB(store), fake_repositories(store)), store


def stored_status(store):
    return store.complaints[COMPLAINT]["status"]


def test_the_grid_has_40_cells():
    assert len(CELLS) == 40 and len(ALLOWED) == 5 and len(WRONG_ROLE) == 1


@pytest.mark.parametrize("current, target, role", CELLS)
def test_every_status_pair(current, target, role):
    service, store = make_service(current)
    cell = (current, target, role)

    if cell in ALLOWED:
        result = service.change_status(COMPLAINT, target, "Rule grid check.", role=role)
        assert result["status"] == target
        assert stored_status(store) == target
        return

    expected = ForbiddenRole if cell in WRONG_ROLE else InvalidTransition
    with pytest.raises(expected):
        service.change_status(COMPLAINT, target, "Rule grid check.", role=role)
    assert stored_status(store) == current


@pytest.mark.parametrize("status, amount, closes", [
    ("In Review", "1000.00", True),    # BR-006: exactly 1,000.00 needs no approval
    ("In Review", "1000.01", False),   # strictly above: APPROVAL_REQUIRED
    ("Escalated", "0.00", True),
])
def test_close_boundary(status, amount, closes):
    service, store = make_service(status)
    if closes:
        result = service.close(COMPLAINT, Decimal(amount), **CLOSE_BODY)
        assert result["status"] == "Closed" and result["date_closed"] is not None
        assert stored_status(store) == "Closed"
    else:
        with pytest.raises(ApprovalRequired):
            service.close(COMPLAINT, Decimal(amount), **CLOSE_BODY)
        assert stored_status(store) == status


def test_analyst_cannot_close():
    service, store = make_service("In Review")
    with pytest.raises(ForbiddenRole):
        service.close(COMPLAINT, Decimal("0.00"), role="Analyst", actor_id="EMP001")
    assert stored_status(store) == "In Review"


@pytest.mark.parametrize("status", ["Open", "Pending Approval", "Closed"])
def test_close_needs_in_review_or_escalated(status):
    service, store = make_service(status)
    with pytest.raises(InvalidTransition):   # Closed is terminal
        service.close(COMPLAINT, Decimal("0.00"), **CLOSE_BODY)
    assert stored_status(store) == status
