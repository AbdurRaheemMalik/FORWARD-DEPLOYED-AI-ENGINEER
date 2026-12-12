"""In-memory fakes for unit and API tests (Exercise 3.1.2). No database needed.

    store = FakeStore.sample()
    service = ComplaintService(FakeDB(store), fake_repositories(store), today=lambda: date(2026, 9, 1))

FakeDB.transaction() copies the store first and puts the copy back if the block
raises, so the fakes roll back like the real database does.
"""
import copy
from contextlib import contextmanager
from datetime import date

from src.services.complaint_service import Repositories


class FakeStore:
    def __init__(self):
        self.customers, self.accounts, self.complaints = {}, {}, {}
        self.history, self.requests = [], []

    @classmethod
    def sample(cls):
        s = cls()
        s.customers["CUS001"] = {"customer_id": "CUS001", "first_name": "Taylor", "last_name": "Wilson",
                                "segment": "Premium"}
        s.accounts["ACC001"] = {"account_id": "ACC001", "customer_id": "CUS001", "account_type": "Mortgage",
                                "status": "ACTIVE"}
        for cid, status in [("CMP001", "Open"), ("CMP002", "In Review"), ("CMP003", "Escalated"),
                            ("CMP004", "Closed"), ("CMP005", "Pending Approval")]:
            s.complaints[cid] = {"complaint_id": cid, "customer_id": "CUS001", "account_id": None,
                                 "category": "Fees", "status": status, "date_opened": date(2026, 8, 1),
                                 "date_closed": date(2026, 8, 20) if status == "Closed" else None,
                                 "channel": "Web", "priority": "Medium"}
            s.history.append({"history_id": f"H{len(s.history) + 1:05d}", "complaint_id": cid,
                              "old_status": None, "new_status": status, "changed_at": date(2026, 8, 1),
                              "changed_by_role": "System"})
        return s


class FakeDB:
    def __init__(self, store):
        self.store = store

    @contextmanager
    def transaction(self):
        saved = copy.deepcopy(self.store.__dict__)
        try:
            yield None
        except Exception:
            self.store.__dict__.clear()
            self.store.__dict__.update(saved)
            raise


class FakeCustomers:
    def __init__(self, s): self.s = s
    def get_by_id(self, customer_id): return self.s.customers.get(customer_id)


class FakeAccounts:
    def __init__(self, s): self.s = s
    def get_for_customer(self, customer_id):
        return sorted((a for a in self.s.accounts.values() if a["customer_id"] == customer_id),
                      key=lambda a: a["account_id"])
    def get_by_id(self, account_id):
        row = self.s.accounts.get(account_id)
        return dict(row) if row else None
    def update(self, account_id, **fields):
        if account_id not in self.s.accounts:
            return 0
        self.s.accounts[account_id].update(fields)
        return 1


class FakeComplaints:
    def __init__(self, s): self.s = s
    def get_by_id(self, complaint_id):
        row = self.s.complaints.get(complaint_id)
        return dict(row) if row else None
    def find(self, category=None, status=None, limit=20, customer_id=None, offset=0):
        rows = [dict(c) for _, c in sorted(self.s.complaints.items())
                if (not category or c["category"] == category) and (not status or c["status"] == status)
                and (not customer_id or c["customer_id"] == customer_id)]
        return rows[offset:offset + limit]
    def update_status(self, complaint_id, status, date_closed=None):
        self.s.complaints[complaint_id].update(status=status, date_closed=date_closed)
        return 1
    def add(self, customer_id, account_id, channel, category, priority, complaint_text, received_at):
        complaint_id = f"CMP{max(int(c[3:]) for c in self.s.complaints) + 1:03d}"
        self.s.complaints[complaint_id] = {
            "complaint_id": complaint_id, "customer_id": customer_id, "account_id": account_id,
            "channel": channel, "category": category, "priority": priority, "status": "Open",
            "complaint_text": complaint_text, "date_opened": received_at.date(), "date_closed": None}
        return complaint_id


class FakeHistory:
    def __init__(self, s): self.s = s
    def get_for_complaint(self, complaint_id):
        return [h for h in self.s.history if h["complaint_id"] == complaint_id]
    def add(self, complaint_id, old_status, new_status, changed_at, changed_by_role):
        history_id = f"H{len(self.s.history) + 1:05d}"
        self.s.history.append({"history_id": history_id, "complaint_id": complaint_id, "old_status": old_status,
                               "new_status": new_status, "changed_at": changed_at,
                               "changed_by_role": changed_by_role})
        return history_id


class FakeRequests:
    def __init__(self, s): self.s = s
    def get_for_complaint(self, complaint_id):
        return [r for r in self.s.requests if r.get("complaint_id") == complaint_id]


def fake_repositories(store):
    return lambda _conn: Repositories(FakeCustomers(store), FakeAccounts(store), FakeComplaints(store),
                                      FakeHistory(store), FakeRequests(store))
