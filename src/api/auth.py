"""JWT sign-in for the agent routes (NOT IN CONTRACT v2.2.0, whose routes use actor headers).

A token is signed with JWT_SECRET (HS256) and says who the caller is:
    {"sub": "EMP002", "role": "Supervisor", "actor_type": "human", "iat": ..., "exp": ...}
Changing any claim breaks the signature, so a caller cannot choose their own role.
get_token_actor returns the same Actor as the headers did, so nothing downstream changes.

Dev tokens (no passwords exist yet; the role comes from the employee table):
    .venv/bin/python -m src.api.auth EMP002
In production the bank's sign-in system would issue the token instead.
"""
import sys
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.api.deps import ACTOR_ID, ACTOR_TYPES, ROLES, Actor
from src.api.errors import ApiError
from src.config import get_settings

ALGORITHM = "HS256"
TOKEN_HOURS = 8
CLAIMS = ["sub", "role", "actor_type", "exp"]
bearer = HTTPBearer(auto_error=False)   # missing token -> our 401, not FastAPI's 403


def _secret():
    secret = get_settings().jwt_secret
    if not secret:
        raise ApiError(503, "DEPENDENCY_UNAVAILABLE", "Sign-in is not configured (JWT_SECRET).")
    return secret


def make_token(actor_id, role, actor_type="human", hours=TOKEN_HOURS):
    now = datetime.now(timezone.utc)
    claims = {"sub": actor_id, "role": role, "actor_type": actor_type,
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
    if not (isinstance(claims["sub"], str) and ACTOR_ID.match(claims["sub"])
            and claims["role"] in ROLES and claims["actor_type"] in ACTOR_TYPES):
        raise _invalid("Invalid token.")
    return Actor(actor_id=claims["sub"], role=claims["role"], actor_type=claims["actor_type"])


def main():
    """Print a token for one employee; their role is read from the employee table."""
    from src.data.database_manager import DatabaseManager
    from src.model.employee import Employee

    if len(sys.argv) != 2:
        sys.exit("Usage: python -m src.api.auth EMP001")
    employee_id = sys.argv[1].strip().upper()
    with DatabaseManager().transaction() as session:
        employee = session.get(Employee, employee_id)
        role = employee.role if employee else None
    if role not in ROLES:
        sys.exit(f"No Analyst or Supervisor with ID {employee_id}.")
    print(make_token(employee_id, role))


if __name__ == "__main__":
    main()
