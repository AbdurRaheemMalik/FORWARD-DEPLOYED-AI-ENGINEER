from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column
from .base import Base


class ServiceRequest(Base):
    """Matches bank.db: a service request belongs to a customer and account, not a complaint."""
    __tablename__ = "service_request"
    request_id: Mapped[str] = mapped_column(String, primary_key=True)
    customer_id: Mapped[str | None] = mapped_column(ForeignKey("customer.customer_id"))
    account_id: Mapped[str | None] = mapped_column(ForeignKey("account.account_id"))
    request_type: Mapped[str | None] = mapped_column(String)
    status: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime | None] = mapped_column(DateTime)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)
