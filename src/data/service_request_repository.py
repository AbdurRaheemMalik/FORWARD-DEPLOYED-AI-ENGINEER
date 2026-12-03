from sqlalchemy import select
from sqlalchemy.orm import Session
from src.model.complaint import Complaint
from src.model.service_request import ServiceRequest


class ServiceRequestRepository:
    def __init__(self, session: Session):
        self._session = session

    def get_for_complaint(self, complaint_id):
        """The service requests on the complaint's account (bank.db has no complaint_id on
        service_request). Only request_id, request_type, status, created_date (the date of
        created_at); ordered by created_at, request_id."""
        stmt = (
            select(ServiceRequest.request_id, ServiceRequest.request_type,
                   ServiceRequest.status, ServiceRequest.created_at)
            .join(Complaint, Complaint.account_id == ServiceRequest.account_id)
            .where(Complaint.complaint_id == complaint_id)
            .order_by(ServiceRequest.created_at, ServiceRequest.request_id)
        )
        return [{"request_id": row.request_id, "request_type": row.request_type,
                 "status": row.status,
                 "created_date": row.created_at.date() if row.created_at else None}
                for row in self._session.execute(stmt)]
