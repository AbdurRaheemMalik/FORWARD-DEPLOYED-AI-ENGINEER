from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from src.data.account_repository import AccountRepository
from src.data.complaint_repository import ComplaintRepository
from src.data.customer_repository import CustomerRepository
from src.data.history_repository import HistoryRepository
from src.data.service_request_repository import ServiceRequestRepository
from src.domain.errors import (AccountActionRefused, AccountNotFound, AccountNotOwned, ApprovalRequired,
                               ComplaintNotFound, CustomerNotFound, ForbiddenRole, InvalidTransition)
from src.domain.models import CLOSABLE, ComplaintStatus, Role, needs_approval, transition_problem


@dataclass
class Repositories:
    """The five repos, all on one connection."""
    customers: object
    accounts: object
    complaints: object
    history: object
    requests: object

def make_repositories(conn):
    """Build the real repos on this connection (tests pass fakes instead)."""
    return Repositories(CustomerRepository(conn), AccountRepository(conn), ComplaintRepository(conn),
                        HistoryRepository(conn), ServiceRequestRepository(conn))

# Contract fields the service hands to the API. The API's Strict response models
# reject anything else (a 500, never a leak), so extra columns stop here.
CUSTOMER_FIELDS = ("customer_id", "first_name", "last_name", "segment")
ACCOUNT_FIELDS = ("account_id", "customer_id", "account_type", "status")
COMPLAINT_FIELDS = ("complaint_id", "customer_id", "account_id", "category", "status", "priority",
                    "channel", "date_opened", "date_closed", "summary", "disputed_amount_cad")
LIST_FIELDS = ("complaint_id", "customer_id", "category", "status", "priority", "date_opened")
ACTIVE, CLOSED_ACCOUNT = "ACTIVE", "CLOSED"   # account.status values in bank.db


def _pick(row, fields):
    """Keep only contract fields."""
    return {name: row[name] for name in fields if name in row}


def audit_event_id_for(history_id):
    """H00265 -> AUD-000265."""
    return f"AUD-{int(history_id[1:]):06d}"

class ComplaintService:
    def __init__(self, db, repositories=make_repositories, today=date.today):
        """Inject the db, repos and clock so tests can swap in fakes."""
        self.db = db
        self.repositories = repositories
        self.today = today

    def get_customer(self, customer_id):
        """Customer or 404."""
        with self.db.transaction() as conn:
            customer = self.repositories(conn).customers.get_by_id(customer_id)
            if customer is None:
                raise CustomerNotFound(f"Customer {customer_id} not found.")
            return _pick(_row(customer), CUSTOMER_FIELDS)

    def get_accounts(self, customer_id):
        """Customer's accounts, or 404 if no customer."""
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            if repos.customers.get_by_id(customer_id) is None:
                raise CustomerNotFound(f"Customer {customer_id} not found.")
            accounts = [_pick(_row(a), ACCOUNT_FIELDS)
                        for a in repos.accounts.get_for_customer(customer_id)]
            return {"customer_id": customer_id, "accounts": accounts}

    def get_complaint(self, complaint_id):
        """Complaint + history + service requests, or 404."""
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            complaint = repos.complaints.get_by_id(complaint_id)
            if complaint is None:
                raise ComplaintNotFound(f"Complaint {complaint_id} not found.")
            return self._complaint_with_children(repos, _contract_complaint(_row(complaint)))

    def list_complaints(self, category=None, status=None, limit=20, customer_id=None, offset=0):
        with self.db.transaction() as conn:
            rows = self.repositories(conn).complaints.find(category, status, limit, customer_id, offset)
            return [_pick(_contract_complaint(_row(c)), LIST_FIELDS) for c in rows]

    def create_complaint(self, customer_id, account_id, channel, category, priority, complaint_text,
                         role, actor_id=None):
        """Check customer + account, insert Open + first history row. (Not in contract v2.2.0.)"""
        role = _v(role)
        # ---- TRANSACTION OPENS: complaint and first history row commit together ----
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            if repos.customers.get_by_id(customer_id) is None:
                raise CustomerNotFound(f"Customer {customer_id} not found.")
            if account_id is not None:
                owned = {_row(a)["account_id"] for a in repos.accounts.get_for_customer(customer_id)}
                if account_id not in owned:
                    raise AccountNotOwned(f"Account {account_id} does not belong to {customer_id}.",
                                          details=[{"field": "account_id",
                                                    "issue": "not an account of this customer"}])
            now = datetime.now(timezone.utc)
            complaint_id = repos.complaints.add(customer_id, account_id, _v(channel), _v(category),
                                                _v(priority), complaint_text, now)  # write 1: INSERT complaint
            repos.history.add(complaint_id, None, ComplaintStatus.OPEN.value, now, role)  # write 2: INSERT history
            created = _contract_complaint(_row(repos.complaints.get_by_id(complaint_id)))
            return self._complaint_with_children(repos, created)
        # ---- TRANSACTION CLOSES ----

    def _complaint_with_children(self, repos, complaint):
        """Attach history (dates only) and linked service requests."""
        complaint["history"] = [{**row, "changed_at": _as_date(row["changed_at"])}
                                for row in repos.history.get_for_complaint(complaint["complaint_id"])]
        complaint["linked_service_requests"] = repos.requests.get_for_complaint(complaint["complaint_id"])
        return complaint

    def change_status(self, complaint_id, target_status, reason, role, actor_id=None):
        """Check the rules, then update status + add history in one transaction."""
        target, role = _v(target_status), _v(role)
        # ---- TRANSACTION OPENS: everything below commits together or not at all ----
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            complaint = repos.complaints.get_by_id(complaint_id)
            if complaint is None:
                raise ComplaintNotFound(f"Complaint {complaint_id} not found.")
            current = _row(complaint)["status"]

            problem = transition_problem(current, target, role)
            if problem == "INVALID_TRANSITION":
                ending = "; use close_complaint." if target == ComplaintStatus.CLOSED else "."
                raise InvalidTransition(f"Cannot move {complaint_id} from {current} to {target}{ending}")
            if problem == "FORBIDDEN_ROLE":
                raise ForbiddenRole(f"{role} cannot move {complaint_id} from {current} to {target}.")

            changed_at = datetime.now(timezone.utc)
            repos.complaints.update_status(complaint_id, target, date_closed=None)  # write 1: UPDATE complaint
            history_id = repos.history.add(complaint_id, current, target, changed_at, role)  # write 2: INSERT history
            return {"complaint_id": complaint_id, "previous_status": current, "status": target,
                    "changed_by": actor_id, "changed_at": changed_at,
                    "audit_event_id": audit_event_id_for(history_id)}  # built from the new history_id
        # ---- TRANSACTION CLOSES: commit on return, rollback if anything above raised ----

    def close(self, complaint_id, compensation_cad=Decimal("0"), role="Supervisor", actor_id=None):
        """Supervisor only, from In Review/Escalated, compensation <= 1000; sets Closed + date_closed."""
        role = _v(role)
        if role != Role.SUPERVISOR:
            raise ForbiddenRole(f"{role} cannot close a complaint.")
        # ---- TRANSACTION OPENS: everything below commits together or not at all ----
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            complaint = repos.complaints.get_by_id(complaint_id)
            if complaint is None:
                raise ComplaintNotFound(f"Complaint {complaint_id} not found.")
            current = _row(complaint)["status"]

            if ComplaintStatus(current) not in CLOSABLE:
                raise InvalidTransition(f"{complaint_id} cannot be closed from {current}.")
            if needs_approval(compensation_cad):
                raise ApprovalRequired(f"Compensation of CAD {compensation_cad} needs approval.")

            closed = ComplaintStatus.CLOSED.value
            date_closed = self.today()
            repos.complaints.update_status(complaint_id, closed, date_closed=date_closed)  # write 1: UPDATE complaint
            history_id = repos.history.add(complaint_id, current, closed,
                                           datetime.now(timezone.utc), role)  # write 2: INSERT history
            return {"complaint_id": complaint_id, "previous_status": current, "status": closed,
                    "date_closed": date_closed, "closed_by": actor_id, "approval_id": None,
                    "audit_event_id": audit_event_id_for(history_id)}  # built from the new history_id
        # ---- TRANSACTION CLOSES: commit on return, rollback if anything above raised ----


    # ---------- accounts (agent tools; not in contract v2.2.0) ----------

    def update_balance(self, customer_id, account_id, amount_cad, role, actor_id=None):
        """Add amount_cad to the balance (negative = withdraw). A change above CAD 1,000
        either way needs a Supervisor; the balance can never go below zero."""
        role, amount = _v(role), Decimal(str(amount_cad))
        if amount == 0:
            raise AccountActionRefused("The amount must not be zero.")
        if needs_approval(abs(amount)) and role != Role.SUPERVISOR:
            raise ApprovalRequired(f"A change of CAD {abs(amount):,.2f} is above CAD 1,000.00, "
                                   "so a Supervisor must make it.")
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            account = self._customer_account(repos, customer_id, account_id)
            if account["status"] != ACTIVE:
                raise AccountActionRefused(f"Account {account_id} is {account['status']}, not ACTIVE.")
            before = Decimal(str(account["current_balance"] or 0))
            after = before + amount
            if after < 0:
                raise AccountActionRefused(f"Account {account_id} holds CAD {before:,.2f}; "
                                           f"withdrawing CAD {-amount:,.2f} would make it negative.")
            repos.accounts.update(account_id, current_balance=after)
            return {"account_id": account_id, "customer_id": customer_id, "previous_balance": before,
                    "current_balance": after, "changed_by": actor_id}

    def delete_account(self, customer_id, account_id, role, actor_id=None):
        """Supervisor only, and the balance must be zero. The row is kept and marked CLOSED,
        because complaints and service requests still refer to the account (foreign keys)
        and bank records must be retained."""
        role = _v(role)
        if role != Role.SUPERVISOR:
            raise ForbiddenRole(f"{role} cannot delete an account.")
        with self.db.transaction() as conn:
            repos = self.repositories(conn)
            account = self._customer_account(repos, customer_id, account_id)
            if account["status"] == CLOSED_ACCOUNT:
                raise AccountActionRefused(f"Account {account_id} is already closed.")
            balance = Decimal(str(account["current_balance"] or 0))
            if balance != 0:
                raise AccountActionRefused(f"Account {account_id} still holds CAD {balance:,.2f}; "
                                           "it must be zero before the account is deleted.")
            repos.accounts.update(account_id, status=CLOSED_ACCOUNT)
            return {"account_id": account_id, "customer_id": customer_id,
                    "previous_status": account["status"], "status": CLOSED_ACCOUNT,
                    "deleted_by": actor_id}

    def _customer_account(self, repos, customer_id, account_id):
        """The account as a dict, checked to exist and to belong to the customer."""
        account = repos.accounts.get_by_id(account_id)
        if account is None:
            raise AccountNotFound(f"Account {account_id} not found.")
        account = _row(account)
        if account["customer_id"] != customer_id:
            raise AccountNotOwned(f"Account {account_id} does not belong to {customer_id}.")
        return account

def _contract_complaint(row):
    """Database names -> contract names (received_at -> date_opened, complaint_text ->
    summary), then keep only contract fields."""
    if "date_opened" not in row and "received_at" in row:
        row["date_opened"] = _as_date(row["received_at"])
    if "summary" not in row and "complaint_text" in row:
        row["summary"] = row["complaint_text"]   # what the customer said
    return _pick(row, COMPLAINT_FIELDS)


def _as_date(value):
    """datetime -> date; anything else unchanged."""
    return value.date() if isinstance(value, datetime) else value


def _v(value):
    """Enum -> plain string."""
    return getattr(value, "value", value)


def _row(record):
    """Fake dict or ORM row -> plain dict."""
    if isinstance(record, dict):
        return dict(record)
    return {c.name: getattr(record, c.name) for c in record.__table__.columns}