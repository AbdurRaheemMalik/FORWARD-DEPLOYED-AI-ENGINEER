"""T-003, T-008 and T-009 (Exercise 3.2.2). Routes only translate; the service decides."""
from fastapi import APIRouter, Depends, Path

from src.api.deps import Actor, get_actor, get_service
from src.api.schemas import (COMPLAINT_ID, CloseComplaintRequest, CloseComplaintResult, Complaint,
                             ComplaintCreate,
                             StatusUpdateRequest, StatusUpdateResult)

router = APIRouter(prefix="/complaints")

ComplaintId = Path(pattern=COMPLAINT_ID, examples=["CMP001"])


@router.get("/{complaint_id}", response_model=Complaint, operation_id="get_complaint",
            tags=["Read tools"])
def get_complaint(complaint_id: str = ComplaintId, actor: Actor = Depends(get_actor),
                  service=Depends(get_service)):
    return service.get_complaint(complaint_id)


@router.patch("/{complaint_id}/status", response_model=StatusUpdateResult,
              operation_id="update_complaint_status", tags=["Case actions"])
def update_complaint_status(body: StatusUpdateRequest, complaint_id: str = ComplaintId,
                            actor: Actor = Depends(get_actor), service=Depends(get_service)):
    return service.change_status(complaint_id, body.target_status, body.reason,
                                 role=actor.role, actor_id=actor.actor_id)


@router.post("/{complaint_id}/close", response_model=CloseComplaintResult,
             operation_id="close_complaint", tags=["Case actions"])
def close_complaint(body: CloseComplaintRequest, complaint_id: str = ComplaintId,
                    actor: Actor = Depends(get_actor), service=Depends(get_service)):
    return service.close(complaint_id, body.resolution.compensation_cad,
                         role=actor.role, actor_id=actor.actor_id)

# NOT IN CONTRACT v2.2.0: it removed POST /complaints, because complaints come from an
# upstream system. Kept for local demos; the server assigns the id and starts it as Open.
@router.post("", response_model=Complaint, status_code=201, operation_id="create_complaint",
             tags=["Case actions"])
def create_complaint(body: ComplaintCreate, actor: Actor = Depends(get_actor),
                     service=Depends(get_service)):
    return service.create_complaint(body.customer_id, body.account_id, body.channel, body.category,
                                    body.priority, body.complaint_text,
                                    role=actor.role, actor_id=actor.actor_id)
