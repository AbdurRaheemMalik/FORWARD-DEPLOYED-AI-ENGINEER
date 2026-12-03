"""Seed a small contract-shaped SQLite database for the integration tests (Exercise 3.3.1).

    python -m src.data.seed_database --reset

Writes docs/database/contract_seed.db (or $SEED_DB_PATH). It never touches bank.db.
The data uses the contract's statuses and roles; IDs follow our CUS/ACC/CMP format.
Known starting state (the brief's numbers, with our IDs):
    120 complaints, 24 Open; CMP001 Open; CMP005 In Review;
    CMP017 belongs to CUS096 / ACC096, which has 2 service requests (linked via the account).
"""
import argparse
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from src.config import DEFAULT_DB_PATH
from src.data.database_manager import DatabaseManager
from src.model import Account, Base, Complaint, ComplaintStatusHistory, Customer, Employee
from src.model.service_request import ServiceRequest

DEFAULT_PATH = DEFAULT_DB_PATH   # the same file the app uses

TOTAL_COMPLAINTS = 120
OPEN_COMPLAINTS = 24
CATEGORIES = ["Fees", "Card or Transaction Dispute", "Digital Banking", "Service Quality",
              "Mortgage Servicing", "Account Access"]
# The status path that leads to each final status (oldest first).
PATHS = {"Open": ["Open"], "In Review": ["Open", "In Review"],
         "Escalated": ["Open", "In Review", "Escalated"], "Closed": ["Open", "In Review", "Closed"]}
# The first five are fixed (the tests name them); after that, n % 5 picks the status,
# which gives 23 more Open (CMP010, CMP015 ... CMP120): 24 in total.
FIRST_FIVE = ["Open", "In Review", "Escalated", "Closed", "In Review"]
BY_REMAINDER = ["Open", "In Review", "Escalated", "Closed", "In Review"]
LINKED_COMPLAINT, LINKED_CUSTOMER, LINKED_ACCOUNT = "CMP017", "CUS096", "ACC096"


def final_status(n):
    return FIRST_FIVE[n - 1] if n <= 5 else BY_REMAINDER[n % 5]


def complaint_rows():
    """(complaint_id, customer_id, account_id, category, status path, date opened)."""
    for n in range(1, TOTAL_COMPLAINTS + 1):
        complaint_id = f"CMP{n:03d}"
        customer, account = ((LINKED_CUSTOMER, LINKED_ACCOUNT) if complaint_id == LINKED_COMPLAINT
                             else ("CUS001", "ACC001"))
        opened = date(2026, 4, 1) + timedelta(days=n)
        yield complaint_id, customer, account, CATEGORIES[n % len(CATEGORIES)], PATHS[final_status(n)], opened


def seed_path():
    return Path(os.getenv("SEED_DB_PATH", DEFAULT_PATH))


def seed(path, reset=False):
    path = Path(path)
    if path.name == "bank.db":   # --reset deletes the file first
        raise SystemExit("Refusing to seed bank.db: it holds the Week 2 data.")
    if path.exists():
        if not reset:
            raise SystemExit(f"{path} already exists; use --reset to rebuild it.")
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)

    db = DatabaseManager(f"sqlite:///{path}")
    Base.metadata.create_all(db.engine)
    with db.transaction() as session:
        session.add_all([
            Employee(employee_id="EMP001", first_name="Ana", last_name="Lyst", role="Analyst"),
            Employee(employee_id="EMP002", first_name="Sam", last_name="Super", role="Supervisor"),
            Customer(customer_id="CUS001", first_name="Taylor", last_name="Wilson", segment="Premium"),
            Customer(customer_id=LINKED_CUSTOMER, first_name="Jordan", last_name="Lee", segment="Retail"),
        ])
        session.flush()   # no relationship(): insert parents before children
        session.add_all([
            Account(account_id="ACC001", customer_id="CUS001", account_number="000123456",
                    account_type="Chequing", status="ACTIVE", current_balance=0,
                    opened_date=date(2024, 1, 1)),
            Account(account_id=LINKED_ACCOUNT, customer_id=LINKED_CUSTOMER, account_number="000654321",
                    account_type="Credit Card", status="ACTIVE", current_balance=0,
                    opened_date=date(2024, 2, 1)),
        ])
        session.flush()

        history_number = 0
        for complaint_id, customer_id, account_id, category, statuses, opened in complaint_rows():
            session.add(Complaint(
                complaint_id=complaint_id, customer_id=customer_id, account_id=account_id,
                channel="Web", category=category, complaint_text="Synthetic complaint.",
                priority="Medium", status=statuses[-1],
                received_at=datetime.combine(opened, datetime.min.time()),
                date_closed=opened if statuses[-1] == "Closed" else None))
            session.flush()
            old = None
            for new in statuses:
                history_number += 1
                session.add(ComplaintStatusHistory(
                    history_id=f"H{history_number:05d}", complaint_id=complaint_id,
                    old_status=old, new_status=new,
                    changed_at=datetime.combine(opened, datetime.min.time()),
                    changed_by_role="System" if old is None else "Analyst"))
                old = new

        session.add_all([
            ServiceRequest(request_id="SR00001", customer_id=LINKED_CUSTOMER, account_id=LINKED_ACCOUNT,
                           request_type="Transaction Investigation", status="Completed",
                           created_at=datetime(2026, 4, 20, 9, 0)),
            ServiceRequest(request_id="SR00002", customer_id=LINKED_CUSTOMER, account_id=LINKED_ACCOUNT,
                           request_type="Fee Review", status="Open",
                           created_at=datetime(2026, 4, 22, 9, 0)),
        ])
    db.engine.dispose()
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="delete and rebuild the file")
    args = parser.parse_args()
    path = seed(seed_path(), reset=args.reset)
    print(f"Seeded {path} ({TOTAL_COMPLAINTS} complaints, {OPEN_COMPLAINTS} Open).")


if __name__ == "__main__":
    main()
