"""JWT sign-in for the agent routes (src/api/auth.py): only a token signed with JWT_SECRET,
unchanged and unexpired, gets through, and the role is the one inside it."""
import jwt
import pytest
from fastapi.security import HTTPAuthorizationCredentials

from src.api import auth
from src.api.auth import get_token_actor, make_token
from src.api.deps import Actor
from src.api.errors import ApiError

SECRET = "test-secret-" + "x" * 40


@pytest.fixture(autouse=True)
def jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", SECRET)


def actor_from(token):
    return get_token_actor(HTTPAuthorizationCredentials(scheme="Bearer", credentials=token))


def refused(token):
    with pytest.raises(ApiError) as caught:
        actor_from(token)
    assert caught.value.http_status == 401 and caught.value.code == "UNAUTHENTICATED"
    return caught.value.message


def signed(claims, secret=SECRET):
    return jwt.encode(claims, secret, algorithm="HS256")


def test_valid_token_gives_the_actor_inside_it():
    assert actor_from(make_token("EMP002", "Supervisor")) == Actor("EMP002", "Supervisor", "human")


def test_missing_token_is_401():
    with pytest.raises(ApiError) as caught:
        get_token_actor(None)
    assert caught.value.message == "Missing bearer token."


def test_expired_token_is_401():
    assert refused(make_token("EMP001", "Analyst", hours=-1)) == "Token has expired."


def test_edited_token_is_401():
    """An Analyst swaps in a Supervisor payload but keeps their own signature."""
    header, _, signature = make_token("EMP001", "Analyst").split(".")
    _, payload, _ = signed({"sub": "EMP001", "role": "Supervisor", "actor_type": "human",
                            "exp": 9999999999}, secret="guess-" + "z" * 40).split(".")
    assert refused(f"{header}.{payload}.{signature}") == "Invalid token."


@pytest.mark.parametrize("token", [
    "not-a-token",
    signed({"sub": "EMP001", "role": "Supervisor", "actor_type": "human", "exp": 9999999999}, secret="wrong-" + "y" * 40),
    signed({"sub": "EMP001", "role": "Customer", "actor_type": "human", "exp": 9999999999}),
    signed({"sub": "someone", "role": "Analyst", "actor_type": "human", "exp": 9999999999}),
    signed({"sub": "EMP001", "role": "Analyst", "actor_type": "human"}),          # no expiry
    jwt.encode({"sub": "EMP001", "role": "Supervisor", "actor_type": "human", "exp": 9999999999},
               None, algorithm="none"),                                          # unsigned
])
def test_bad_tokens_are_401(token):
    assert refused(token) == "Invalid token."


def test_no_secret_configured_is_503(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "")
    with pytest.raises(ApiError) as caught:
        actor_from("anything")
    assert caught.value.http_status == 503


def test_dev_command_reads_the_role_from_the_employee_table(monkeypatch, capsys):
    class Session:
        def get(self, _model, employee_id):
            return {"EMP002": type("E", (), {"role": "Supervisor"})}.get(employee_id)

    class DB:
        def transaction(self):
            from contextlib import nullcontext
            return nullcontext(Session())

    monkeypatch.setattr("src.data.database_manager.DatabaseManager", DB)
    monkeypatch.setattr("sys.argv", ["auth", "emp002"])
    auth.main()
    assert actor_from(capsys.readouterr().out.strip()).role == "Supervisor"
    monkeypatch.setattr("sys.argv", ["auth", "EMP404"])
    with pytest.raises(SystemExit, match="No Analyst or Supervisor"):
        auth.main()
