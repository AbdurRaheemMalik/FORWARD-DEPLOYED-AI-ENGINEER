"""JWT sign-in for the agent routes (src/api/auth.py): only a token signed with JWT_SECRET,
unchanged and unexpired, gets through, and the role is the one inside it."""
import jwt
import pytest
from fastapi.security import HTTPAuthorizationCredentials

from src.api import auth
from src.api.auth import get_token_actor, make_token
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
    actor = actor_from(make_token("EMP002", "Supervisor"))
    assert (actor.actor_id, actor.role, actor.actor_type) == ("EMP002", "Supervisor", "human")
    assert len(actor.session_id) == 16


def test_customer_token_gives_a_customer():
    actor = actor_from(make_token("CUS001", "Customer"))
    assert (actor.actor_id, actor.role) == ("CUS001", "Customer")


def test_each_token_is_a_new_session():
    assert actor_from(make_token("EMP001", "Analyst")).session_id != \
        actor_from(make_token("EMP001", "Analyst")).session_id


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
    signed({"sub": "EMP001", "role": "Supervisor", "actor_type": "human", "sid": "s1", "exp": 9999999999}, secret="wrong-" + "y" * 40),
    signed({"sub": "EMP001", "role": "Customer", "actor_type": "human", "sid": "s1", "exp": 9999999999}),
    signed({"sub": "CUS001", "role": "Analyst", "actor_type": "human", "sid": "s1", "exp": 9999999999}),
    signed({"sub": 123, "role": "Customer", "actor_type": "human", "sid": "s1", "exp": 9999999999}),
    signed({"sub": "someone", "role": "Analyst", "actor_type": "human", "sid": "s1", "exp": 9999999999}),
    signed({"sub": "EMP001", "role": "Analyst", "actor_type": "human", "sid": "s1"}),   # no expiry
    signed({"sub": "EMP001", "role": "Analyst", "actor_type": "human", "exp": 9999999999}),   # no session
    jwt.encode({"sub": "EMP001", "role": "Supervisor", "actor_type": "human", "sid": "s1", "exp": 9999999999},
               None, algorithm="none"),                                          # unsigned
])
def test_bad_tokens_are_401(token):
    assert refused(token) == "Invalid token."


def test_no_secret_configured_is_503(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "")
    with pytest.raises(ApiError) as caught:
        actor_from("anything")
    assert caught.value.http_status == 503


def test_dev_command_reads_the_role_from_the_employee_or_customer_table(monkeypatch, capsys):
    class Session:
        def get(self, model, person_id):
            if model.__name__ == "Customer":
                return {"CUS001": object()}.get(person_id)
            return {"EMP002": type("E", (), {"role": "Supervisor"})}.get(person_id)

    class DB:
        def transaction(self):
            from contextlib import nullcontext
            return nullcontext(Session())

    monkeypatch.setattr("src.data.database_manager.DatabaseManager", DB)
    for person, role in [("emp002", "Supervisor"), ("cus001", "Customer")]:
        monkeypatch.setattr("sys.argv", ["auth", person])
        auth.main()
        assert actor_from(capsys.readouterr().out.strip()).role == role
    for unknown in ["EMP404", "CUS404"]:
        monkeypatch.setattr("sys.argv", ["auth", unknown])
        with pytest.raises(SystemExit, match="No Analyst, Supervisor or customer"):
            auth.main()
