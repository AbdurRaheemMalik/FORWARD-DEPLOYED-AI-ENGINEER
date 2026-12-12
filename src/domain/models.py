from decimal import Decimal
from enum import Enum


class ComplaintStatus(str, Enum):
    OPEN = "Open"
    IN_REVIEW = "In Review"
    PENDING_APPROVAL = "Pending Approval"
    ESCALATED = "Escalated"
    CLOSED = "Closed"


class Category(str, Enum):
    FEES = "Fees"
    CARD_OR_TRANSACTION_DISPUTE = "Card or Transaction Dispute"
    DIGITAL_BANKING = "Digital Banking"
    SERVICE_QUALITY = "Service Quality"
    MORTGAGE_SERVICING = "Mortgage Servicing"
    ACCOUNT_ACCESS = "Account Access"


class Priority(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"


class Channel(str, Enum):
    PHONE = "Phone"
    EMAIL = "Email"
    BRANCH = "Branch"
    WEB = "Web"


class Role(str, Enum):
    ANALYST = "Analyst"
    SUPERVISOR = "Supervisor"
    CUSTOMER = "Customer"   # agent routes only: logs and views their own complaints

S = ComplaintStatus

ALLOWED_TRANSITIONS: dict[tuple[ComplaintStatus, ComplaintStatus], frozenset[Role]] = {
    (S.OPEN, S.IN_REVIEW): frozenset({Role.ANALYST, Role.SUPERVISOR}),
    (S.IN_REVIEW, S.ESCALATED): frozenset({Role.ANALYST, Role.SUPERVISOR}),
    (S.ESCALATED, S.IN_REVIEW): frozenset({Role.SUPERVISOR}),
}
CLOSABLE: frozenset[ComplaintStatus] = frozenset({S.IN_REVIEW, S.ESCALATED})

APPROVAL_THRESHOLD_CAD: Decimal = Decimal("1000.00")

INVALID_TRANSITION = "INVALID_TRANSITION"
FORBIDDEN_ROLE = "FORBIDDEN_ROLE"

def can_transition(current, target, role) -> bool:
    return transition_problem(current, target, role) is None


def transition_problem(current, target, role) -> str | None:
    key = (ComplaintStatus(current), ComplaintStatus(target))
    allowed_roles = ALLOWED_TRANSITIONS.get(key)
    if allowed_roles is None:
        return INVALID_TRANSITION
    if Role(role) not in allowed_roles:
        return FORBIDDEN_ROLE
    return None


def needs_approval(compensation_cad) -> bool:
    return Decimal(str(compensation_cad)) > APPROVAL_THRESHOLD_CAD