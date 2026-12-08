"""Complaint MCP server (stdio): the complaint agent's tools (customers, accounts, complaints).

Started by src/agent/mcp_client.py as a subprocess:  python -m src.agent.complaint_server
Never print() here: stdout is the MCP channel.

`role` and `actor_id` arguments are filled in by mcp_client.py from the caller's actor
headers and hidden from the model, so a question can never choose its own role.
Write tools only run when the request has approve: true (held otherwise, in mcp_client.py);
the service still checks every rule (who may do what, CAD 1,000 approval limit).
"""
import json
import re
from decimal import Decimal
from functools import cache
from typing import Optional

from fastmcp import FastMCP
from sqlalchemy.exc import OperationalError

from src.api.schemas import COMPLAINT_ID, CUSTOMER_ID
from src.data.database_manager import DatabaseManager
from src.domain.errors import DomainError, ForbiddenRole, NotFound
from src.domain.models import Category, Channel, ComplaintStatus, Priority, Role
from src.services.complaint_service import ComplaintService

mcp = FastMCP("complaints")
LIST_LIMIT = 20


@cache
def complaints():
    """Built on first use, so starting the server is fast. Tests replace this."""
    return ComplaintService(DatabaseManager())


def as_text(data):
    """Tools return text the model can read. default=str handles dates and Decimals."""
    return json.dumps(data, default=str)


def clean_id(value):
    """'  cus001 ' -> 'CUS001': the model sometimes sends lowercase or spaces."""
    return value.strip().upper()


# Each tool returns a message specific to what went wrong, so the model can tell the user
# exactly that: a malformed ID, an ID that does not exist, or the database being down.

@mcp.tool
def get_customer(customer_id: str) -> str:
    """Look up a customer by ID, e.g. CUS001."""
    customer_id = clean_id(customer_id)
    if not re.fullmatch(CUSTOMER_ID, customer_id):
        return f"'{customer_id}' is not a valid customer ID. Customer IDs are CUS followed by 3 digits, e.g. CUS001."
    try:
        return as_text(complaints().get_customer(customer_id))
    except NotFound:
        return f"No customer found with ID {customer_id}."
    except OperationalError:
        return f"The customer database is unavailable, so {customer_id} could not be looked up. Try again later."


@mcp.tool
def get_accounts(customer_id: str) -> str:
    """List a customer's accounts (type and status, no balances), e.g. CUS001."""
    customer_id = clean_id(customer_id)
    if not re.fullmatch(CUSTOMER_ID, customer_id):
        return f"'{customer_id}' is not a valid customer ID. Customer IDs are CUS followed by 3 digits, e.g. CUS001."
    try:
        found = complaints().get_accounts(customer_id)
    except NotFound:
        return f"Cannot list accounts: no customer found with ID {customer_id}."
    except OperationalError:
        return f"The account database is unavailable, so accounts for {customer_id} could not be listed. Try again later."
    if not found["accounts"]:
        return f"Customer {customer_id} exists but has no accounts."
    return as_text(found)


@mcp.tool
def get_complaint(complaint_id: str) -> str:
    """Get one complaint with its status history, e.g. CMP001."""
    complaint_id = clean_id(complaint_id)
    if not re.fullmatch(COMPLAINT_ID, complaint_id):
        return f"'{complaint_id}' is not a valid complaint ID. Complaint IDs are CMP followed by 3 digits, e.g. CMP001."
    try:
        return as_text(complaints().get_complaint(complaint_id))
    except NotFound:
        return f"No complaint found with ID {complaint_id}."
    except OperationalError:
        return f"The complaint database is unavailable, so {complaint_id} could not be looked up. Try again later."


@mcp.tool
def list_complaints(customer_id: Optional[str] = None, category: Optional[Category] = None,
                    status: Optional[ComplaintStatus] = None, offset: int = 0) -> str:
    """List complaints, optionally filtered by customer, category and/or status.
    Returns at most 20 summaries, oldest first; use offset to get the next 20.
    Use get_complaint for one complaint's details."""
    offset = max(offset, 0)
    try:
        customer = clean_id(customer_id) if customer_id else None
        rows = complaints().list_complaints(category, status, LIST_LIMIT + 1, customer, offset)
    except OperationalError:
        return "The complaint database is unavailable, so complaints could not be listed. Try again later."
    if not rows:
        return "No complaints match."
    more = len(rows) > LIST_LIMIT
    rows = rows[:LIST_LIMIT]
    shown = f"complaints {offset + 1} to {offset + len(rows)}"
    note = (f" There are more: call again with offset={offset + LIST_LIMIT} and tell the user "
            f"this list is not complete.") if more else " That is all of them."
    return f"{shown}:{note} " + as_text(rows)


# ---------- write tools: each runs only after a human approves it ----------

def act(action, *args):
    """Run one write. A broken rule changes nothing and comes back as a clear sentence."""
    try:
        return "Done: " + as_text(action(*args))
    except ForbiddenRole as exc:
        return f"Not done: {exc.message} Refer it to a Supervisor."
    except DomainError as exc:
        return f"Not done: {exc.message}"
    except OperationalError:
        return "Not done: the database is unavailable, so nothing was changed. Try again later."


@mcp.tool
def create_complaint(customer_id: str, category: Category, priority: Priority, channel: Channel,
                     complaint_text: str, role: Role, actor_id: str,
                     account_id: Optional[str] = None) -> str:
    """Log a new complaint for a customer (status Open). account_id is optional, e.g. ACC001."""
    account_id = clean_id(account_id) if account_id else None
    return act(complaints().create_complaint, clean_id(customer_id), account_id, channel, category,
               priority, complaint_text, role, actor_id)


@mcp.tool
def update_complaint_status(complaint_id: str, status: ComplaintStatus, reason: str,
                            role: Role, actor_id: str) -> str:
    """Move a complaint to a new status, e.g. Open -> In Review. To close one, use close_complaint."""
    return act(complaints().change_status, clean_id(complaint_id), status, reason, role, actor_id)


@mcp.tool
def close_complaint(complaint_id: str, role: Role, actor_id: str, compensation_cad: float = 0) -> str:
    """Close a complaint (Supervisor only, from In Review or Escalated).
    Compensation above CAD 1,000 needs approval first."""
    return act(complaints().close, clean_id(complaint_id), Decimal(str(compensation_cad)), role, actor_id)


@mcp.tool
def update_balance(customer_id: str, account_id: str, amount_cad: float, role: Role, actor_id: str) -> str:
    """Change an account's balance: positive amount_cad deposits, negative withdraws.
    A change above CAD 1,000 either way needs a Supervisor; the balance cannot go below zero."""
    return act(complaints().update_balance, clean_id(customer_id), clean_id(account_id), amount_cad,
               role, actor_id)


@mcp.tool
def delete_account(customer_id: str, account_id: str, role: Role, actor_id: str) -> str:
    """Delete a customer's account at their request (Supervisor only; the balance must be zero).
    The account is marked CLOSED; its records are kept."""
    return act(complaints().delete_account, clean_id(customer_id), clean_id(account_id), role, actor_id)


if __name__ == "__main__":
    mcp.run(transport="stdio", show_banner=False)
