"""Account rules for the agent's write tools (not in contract v2.2.0):
update_balance (CAD 1,000 Supervisor limit, never negative) and delete_account
(Supervisor only, balance must be zero, row kept as CLOSED).
No database: the real ComplaintService runs over the fakes."""
from decimal import Decimal

import pytest

from src.domain.errors import (AccountActionRefused, AccountNotFound, AccountNotOwned, ApprovalRequired,
                               ForbiddenRole)
from src.services.complaint_service import ComplaintService
from tests.fakes import FakeDB, FakeStore, fake_repositories


def make_service(balance="500.00", status="ACTIVE"):
    store = FakeStore.sample()
    store.accounts["ACC001"].update(current_balance=Decimal(balance), status=status)
    store.customers["CUS002"] = {"customer_id": "CUS002", "first_name": "A", "last_name": "B", "segment": "Retail"}
    service = ComplaintService(FakeDB(store), fake_repositories(store))
    # A lambda, not the dict: a rolled-back fake transaction replaces the stored dicts.
    return service, lambda: store.accounts["ACC001"]


@pytest.mark.parametrize("amount, role, allowed", [
    ("1000.00", "Analyst", True),        # the limit itself is allowed
    ("1000.01", "Analyst", False),       # strictly above needs a Supervisor
    ("-1000.01", "Analyst", False),      # withdrawals count too
    ("5000.00", "Supervisor", True),
])
def test_balance_change_limit(amount, role, allowed):
    service, account = make_service(balance="2000.00")
    if allowed:
        result = service.update_balance("CUS001", "ACC001", amount, role=role, actor_id="EMP001")
        assert result["current_balance"] == Decimal("2000.00") + Decimal(amount)
    else:
        with pytest.raises(ApprovalRequired):
            service.update_balance("CUS001", "ACC001", amount, role=role, actor_id="EMP001")
        assert account()["current_balance"] == Decimal("2000.00")


@pytest.mark.parametrize("amount, balance, status, error", [
    ("-500.01", "500.00", "ACTIVE", AccountActionRefused),   # would go negative
    ("0", "500.00", "ACTIVE", AccountActionRefused),
    ("10", "500.00", "CLOSED", AccountActionRefused),
])
def test_balance_change_refused(amount, balance, status, error):
    service, account = make_service(balance=balance, status=status)
    with pytest.raises(error):
        service.update_balance("CUS001", "ACC001", amount, role="Supervisor")
    assert account()["current_balance"] == Decimal(balance)


def test_account_must_exist_and_belong_to_the_customer():
    service, _ = make_service()
    with pytest.raises(AccountNotFound):
        service.update_balance("CUS001", "ACC999", "10", role="Analyst")
    with pytest.raises(AccountNotOwned):
        service.delete_account("CUS002", "ACC001", role="Supervisor")


def test_delete_account_is_supervisor_only():
    service, account = make_service(balance="0")
    with pytest.raises(ForbiddenRole):
        service.delete_account("CUS001", "ACC001", role="Analyst")
    assert account()["status"] == "ACTIVE"


def test_delete_account_needs_zero_balance_and_keeps_the_row():
    service, account = make_service(balance="0.01")
    with pytest.raises(AccountActionRefused):
        service.delete_account("CUS001", "ACC001", role="Supervisor")
    account()["current_balance"] = Decimal("0")
    result = service.delete_account("CUS001", "ACC001", role="Supervisor", actor_id="EMP002")
    assert result == {"account_id": "ACC001", "customer_id": "CUS001", "previous_status": "ACTIVE",
                      "status": "CLOSED", "deleted_by": "EMP002"}
    assert account()["status"] == "CLOSED"
    with pytest.raises(AccountActionRefused):                # already closed
        service.delete_account("CUS001", "ACC001", role="Supervisor")
