from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from src.model.complaint import Complaint


class ComplaintRepository:
    def __init__(self, session: Session):
        self._session = session
    def get_by_id(self, complaint_id):
        return self._session.get(Complaint, complaint_id)
    def get_for_customer(self, customer_id):
        stmt = (
            select(Complaint)
            .where(Complaint.customer_id == customer_id)
            .order_by(Complaint.received_at, Complaint.complaint_id)
        )
        return list(self._session.scalars(stmt))
    def find(self, category=None, status=None, limit=20, customer_id=None, offset=0):
        """Complaints, oldest first, optionally filtered by customer, category and status.
        offset skips that many, for the next page."""
        stmt = (select(Complaint).order_by(Complaint.received_at, Complaint.complaint_id)
                .offset(offset).limit(limit))
        if customer_id:
            stmt = stmt.where(Complaint.customer_id == customer_id)
        if category:
            stmt = stmt.where(Complaint.category == category)
        if status:
            stmt = stmt.where(Complaint.status == status)
        return list(self._session.scalars(stmt))
    def create(self, complaint):
        self._session.add(complaint)
        self._session.flush()
        return complaint
    def next_id(self):
        """'CMP' + (highest number + 1), three digits: CMP121 after CMP120."""
        highest = self._session.scalar(select(func.max(Complaint.complaint_id)))
        number = int(highest[3:]) + 1 if highest else 1
        return f"CMP{number:03d}"
    def add(self, customer_id, account_id, channel, category, priority, complaint_text, received_at):
        """Insert a new Open complaint with next_id() and return its complaint_id."""
        complaint_id = self.next_id()
        self._session.add(Complaint(complaint_id=complaint_id, customer_id=customer_id,
                                    account_id=account_id, channel=channel, category=category,
                                    priority=priority, complaint_text=complaint_text,
                                    status="Open", received_at=received_at, date_closed=None))
        self._session.flush()
        return complaint_id
    def update_status(self, complaint_id, status, date_closed=None):
        """Set status and date_closed (a date for Closed, None otherwise). Returns the row count."""
        stmt = (
            update(Complaint)
            .where(Complaint.complaint_id == complaint_id)
            .values(status=status, date_closed=date_closed)
        )
        return self._session.execute(stmt).rowcount