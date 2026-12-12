"""JWT sign-in for the agent routes (NOT IN CONTRACT v2.2.0, whose routes use actor headers).

A token is signed with JWT_SECRET (HS256) and says who the caller is:
    {"sub": "EMP002", "role": "Supervisor", "actor_type": "human", "sid": "9f2c...", "iat": ..., "exp": ...}
Changing any claim breaks the signature, so a caller cannot choose their own role.
get_token_actor returns the same Actor as the headers did, so nothing downstream changes.
"sid" is a random session ID made with the token: the agents' conversation memory is kept per
sign-in automatically, so no session ID is typed in. A new token starts a new conversation.

Customers sign in too ("sub": "CUS001", "role": "Customer"); the investigation agent then only
works with their own complaints (see investigation_agent.py and mcp_client.py).

Dev tokens (no passwords exist yet; the role comes from the employee or customer table):
    .venv/bin/python -m src.api.auth EMP002
    .venv/bin/python -m src.api.auth CUS001
In production the bank's sign-in system would issue the token instead.
"""
import secrets
import sys
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.api.deps import ACTOR_ID, ACTOR_TYPES, CUSTOMER_ID, CUSTOMER_ROLE, ROLES, Actor
from src.api.errors import ApiError
from src.config import get_settings

ALGORITHM = "HS256"
TOKEN_HOURS = 8
CLAIMS = ["sub", "role", "actor_type", "sid", "exp"]
bearer = HTTPBearer(auto_error=False)   # missing token -> our 401, not FastAPI's 403


def _secret():
    secret = get_settings().jwt_secret
    if not secret:
        raise ApiError(503, "DEPENDENCY_UNAVAILABLE", "Sign-in is not configured (JWT_SECRET).")
    return secret


def make_token(actor_id, role, actor_type="human", hours=TOKEN_HOURS):
    now = datetime.now(timezone.utc)
    claims = {"sub": actor_id, "role": role, "actor_type": actor_type,
              "sid": secrets.token_hex(8),   # this sign-in's conversation
              "iat": now, "exp": now + timedelta(hours=hours)}
    return jwt.encode(claims, _secret(), algorithm=ALGORITHM)


def _invalid(reason):
    return ApiError(401, "UNAUTHENTICATED", reason)


def get_token_actor(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Actor:
    """FastAPI dependency: the Actor from a valid 'Authorization: Bearer <token>' header."""
    if credentials is None:
        raise _invalid("Missing bearer token.")
    try:
        claims = jwt.decode(credentials.credentials, _secret(), algorithms=[ALGORITHM],
                            options={"require": CLAIMS})
    except jwt.ExpiredSignatureError:
        raise _invalid("Token has expired.")
    except jwt.InvalidTokenError:          # bad signature, edited, malformed, missing claim
        raise _invalid("Invalid token.")
    # The ID must match the role: a Customer is CUS###, staff are EMP###.
    id_format = CUSTOMER_ID if claims["role"] == CUSTOMER_ROLE else ACTOR_ID
    if not (isinstance(claims["sub"], str) and id_format.match(claims["sub"])
            and claims["role"] in (*ROLES, CUSTOMER_ROLE) and claims["actor_type"] in ACTOR_TYPES
            and isinstance(claims["sid"], str) and 1 <= len(claims["sid"]) <= 64):
        raise _invalid("Invalid token.")
    return Actor(actor_id=claims["sub"], role=claims["role"], actor_type=claims["actor_type"],
                 session_id=claims["sid"])


def main():
    """Print a token for one person: an employee (role from the employee table) or a
    customer (role Customer, if they are in the customer table)."""
    from src.data.database_manager import DatabaseManager
    from src.model.customer import Customer
    from src.model.employee import Employee

    if len(sys.argv) != 2:
        sys.exit("Usage: python -m src.api.auth EMP001   (or a customer: CUS001)")
    person_id = sys.argv[1].strip().upper()
    with DatabaseManager().transaction() as session:
        if CUSTOMER_ID.match(person_id):
            role = CUSTOMER_ROLE if session.get(Customer, person_id) else None
        else:
            employee = session.get(Employee, person_id)
            role = employee.role if employee and employee.role in ROLES else None
    if role is None:
        sys.exit(f"No Analyst, Supervisor or customer with ID {person_id}.")
    print(make_token(person_id, role))


if __name__ == "__main__":
    main()
