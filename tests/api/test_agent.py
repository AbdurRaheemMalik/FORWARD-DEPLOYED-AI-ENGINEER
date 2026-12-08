"""Complaint and policy agents, and their two MCP servers' tools.

Offline: a scripted fake model replaces Gemini, and the MCP server runs in-memory (same
code as the stdio subprocess, no process start). The app's real lifespan builds the agents,
so the role interceptor, hidden arguments and the approve check are all the real ones.
One test starts the real stdio subprocess.
"""
import asyncio
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_google_genai._common import GoogleGenerativeAIError
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CONNECTION_CLOSED, ErrorData
from sqlalchemy.exc import OperationalError

import src.agent.agent as complaint_module
import src.agent.complaint_server as complaint_server
import src.agent.policy_server as policy_server
import src.agent.mcp_client as mcp_client
import src.agent.policy_agent as policy_module
from src.api.auth import make_token
from src.api.main import create_app
from src.rag.retrieval_service import RetrievalService
from src.services.complaint_service import ComplaintService
from tests.api.conftest import ANALYST, SUPERVISOR
from tests.api.test_policy import FakeStore
from tests.fakes import FakeDB, fake_repositories


@pytest.fixture(autouse=True)
def jwt_secret(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-" + "x" * 40)


@pytest.fixture(autouse=True)
def fake_backends(store, monkeypatch):
    """The server's services run over the fake store and fake policy index."""
    monkeypatch.setattr(complaint_server, "complaints", lambda: ComplaintService(FakeDB(store), fake_repositories(store)))
    monkeypatch.setattr(policy_server, "policies", lambda: RetrievalService(FakeStore(), embed_query=lambda q: [1.0]))


class ScriptedModel(GenericFakeChatModel):
    """Replies with the given messages in order; raises if given an exception.
    Records the tool schemas it was given, to prove what the model can see."""
    seen_tools: dict = {}

    def bind_tools(self, tools, **kwargs):
        self.seen_tools.update({t.name: t.args_schema["properties"] for t in tools})
        return self

    def _generate(self, *args, **kwargs):
        reply = next(self.messages)
        if isinstance(reply, Exception):
            raise reply
        self.messages = iter([reply, *self.messages])
        return super()._generate(*args, **kwargs)


class InMemoryMCP:
    """Stands in for MultiServerMCPClient: real MCP sessions to both servers, in-memory."""
    SERVERS = {"complaints": complaint_server, "policy": policy_server}

    def session(self, name):
        return create_connected_server_and_client_session(self.SERVERS[name].mcp._mcp_server)


@pytest.fixture
def app_with(monkeypatch):
    """A running app (lifespan entered) whose agents use the scripted replies."""
    def start(*replies):
        model = ScriptedModel(messages=iter(replies), seen_tools={})
        monkeypatch.setattr(mcp_client, "client", InMemoryMCP())
        monkeypatch.setattr(mcp_client, "model", model)
        client = TestClient(create_app(db=object(), service=object()))
        client.__enter__()
        client.model = model
        return client
    started = []
    yield lambda *replies: started.append(start(*replies)) or started[-1]
    for client in started:
        client.__exit__(None, None, None)


def call(tool, **args):
    return AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": "1"}])


def bearer(actor):
    """The agent routes take a signed token; ANALYST/SUPERVISOR say whose ({} = no token)."""
    if not actor:
        return {}
    return {"Authorization": "Bearer " + make_token(actor["X-Actor-Id"], actor["X-Actor-Role"])}


def ask(client, name="complaint", headers=ANALYST, **body):
    return client.post(f"/agent/{name}/query", headers=bearer(headers), json={"question": "please help", **body})


def approve(client, headers=ANALYST, **body):
    return ask(client, headers=headers, approve=True, **body)


# ---------- MCP server tools (called directly) ----------

def test_each_server_offers_exactly_its_agents_tools():
    complaint_tools = set(asyncio.run(complaint_server.mcp.get_tools()))
    policy_tools = set(asyncio.run(policy_server.mcp.get_tools()))
    assert complaint_tools == set(complaint_module.TOOLS_BY_ROLE["Supervisor"])
    assert policy_tools == set(policy_module.TOOLS) == {"search_policy"}


def test_search_policy_access_follows_role():
    analyst = policy_server.search_policy.fn("approval limits", role="Analyst")
    supervisor = policy_server.search_policy.fn("approval limits", role="Supervisor")
    assert "KB-001" in analyst and "KB-002" not in analyst          # KB-002 is Restricted
    assert "KB-002" in supervisor


@pytest.mark.parametrize("tool, good, bad_format, missing, message_missing", [
    (complaint_server.get_customer, "cus001", "'CUS1' is not a valid customer ID.", "CUS999",
     "No customer found with ID CUS999."),
    (complaint_server.get_complaint, "cmp001", "'CUS1' is not a valid complaint ID.", "CMP999",
     "No complaint found with ID CMP999."),
    (complaint_server.get_accounts, "cus001", "'CUS1' is not a valid customer ID.", "CUS999",
     "Cannot list accounts: no customer found with ID CUS999."),
])
def test_lookup_tools_give_specific_errors(tool, good, bad_format, missing, message_missing):
    assert "CUS001" in tool.fn(good)                                 # lowercase accepted
    assert tool.fn("cus1").startswith(bad_format)
    assert tool.fn(missing) == message_missing


@pytest.mark.parametrize("tool, value, expected", [
    (complaint_server.get_customer, "CUS001", "The customer database is unavailable"),
    (complaint_server.get_complaint, "CMP001", "The complaint database is unavailable"),
    (complaint_server.get_accounts, "CUS001", "The account database is unavailable"),
])
def test_lookup_tools_report_database_down(monkeypatch, tool, value, expected):
    def down(*args):
        raise OperationalError("SELECT", {}, Exception("unreachable"))
    service = SimpleNamespace(get_customer=down, get_complaint=down, get_accounts=down)
    monkeypatch.setattr(complaint_server, "complaints", lambda: service)
    assert tool.fn(value).startswith(expected)


def test_list_complaints_filters_and_returns_summaries_only():
    result = complaint_server.list_complaints.fn(category="Fees", status="Open")
    assert result.startswith("complaints 1 to 1: That is all of them.")
    assert "CMP001" in result and "CMP002" not in result
    assert "complaint_text" not in result and "summary" not in result
    assert complaint_server.list_complaints.fn(category="Digital Banking") == "No complaints match."


def test_list_complaints_by_customer_pages_and_says_when_there_are_more(store, monkeypatch):
    for n in range(3, 25):                                   # 24 complaints for CUS001 in total
        store.complaints[f"CMP{n:03d}"] = {**store.complaints["CMP001"], "complaint_id": f"CMP{n:03d}"}
    store.complaints["CMP099"] = {**store.complaints["CMP001"], "complaint_id": "CMP099",
                                  "customer_id": "CUS002"}
    first = complaint_server.list_complaints.fn(customer_id=" cus001 ")
    assert first.startswith("complaints 1 to 20: There are more: call again with offset=20")
    assert "CMP099" not in first
    second = complaint_server.list_complaints.fn(customer_id="CUS001", offset=20)
    assert second.startswith("complaints 21 to 24: That is all of them.")


def test_write_tools_explain_refusals(store):
    assert complaint_server.close_complaint.fn("CMP002", role="Analyst", actor_id="EMP001") == \
        "Not done: Analyst cannot close a complaint. Refer it to a Supervisor."
    assert complaint_server.update_balance.fn("CUS001", "ACC001", 5000, role="Analyst", actor_id="EMP001") == \
        "Not done: A change of CAD 5,000.00 is above CAD 1,000.00, so a Supervisor must make it."
    assert complaint_server.delete_account.fn("CUS001", "ACC001", role="Supervisor", actor_id="EMP002").startswith(
        "Not done: Account ACC001 still holds CAD 2,510.33")
    assert store.accounts["ACC001"]["status"] == "ACTIVE"            # nothing changed


def test_write_tools_change_the_store(store):
    assert complaint_server.update_balance.fn("cus001", "acc001", -10.33, role="Analyst", actor_id="EMP001") \
        .startswith("Done:")
    assert str(store.accounts["ACC001"]["current_balance"]) == "2500.00"
    assert complaint_server.update_complaint_status.fn("CMP001", "In Review", "Started", role="Analyst",
                                             actor_id="EMP001").startswith("Done:")
    assert store.complaints["CMP001"]["status"] == "In Review"


# ---------- access control through the real MCP path ----------

def test_model_never_sees_role_or_actor_id(app_with):
    client = app_with(AIMessage(content="ok"), AIMessage(content="ok"), AIMessage(content="ok"))
    for name, headers in [("complaint", ANALYST), ("complaint", SUPERVISOR), ("policy", ANALYST)]:
        ask(client, name, headers=headers)            # the model gets its tool schemas when it runs
    seen = client.model.seen_tools
    assert {"close_complaint", "update_balance", "search_policy"} <= set(seen)
    assert all("role" not in args and "actor_id" not in args for args in seen.values())


def test_tools_depend_on_role(app_with):
    app_with(AIMessage(content="ok"))
    analyst_tools = set(complaint_module.TOOLS_BY_ROLE["Analyst"])
    assert "close_complaint" not in analyst_tools and "delete_account" not in analyst_tools
    assert {"close_complaint", "delete_account"} <= set(complaint_module.TOOLS_BY_ROLE["Supervisor"])


def test_role_comes_from_headers_not_the_model(app_with, store):
    """The model claims Supervisor for a CAD 5,000 deposit; the Analyst header wins."""
    client = app_with(call("update_balance", customer_id="CUS001", account_id="ACC001", amount_cad=5000,
                           role="Supervisor", actor_id="EMP999"), AIMessage(content="Refused."))
    assert approve(client).json() == {"answer": "Refused.", "pending_actions": []}
    assert store.accounts["ACC001"]["current_balance"] == "2510.33"   # unchanged


def test_policy_agent_uses_the_callers_access_level(app_with, monkeypatch):
    """Through the real MCP call (strict argument checking): the role picks the access label."""
    seen = []

    class Spy(RetrievalService):
        def retrieve(self, query, top_k=5, filters=None, rerank=False):
            seen.append(filters["access_label"])
            return super().retrieve(query, top_k, filters, rerank)

    monkeypatch.setattr(policy_server, "policies", lambda: Spy(FakeStore(), embed_query=lambda q: [1.0]))
    client = app_with(call("search_policy", query="What are the approval limits?"), AIMessage(content="ok"),
                      call("search_policy", query="What are the approval limits?"), AIMessage(content="ok"))
    assert ask(client, "policy").status_code == 200
    assert ask(client, "policy", headers=SUPERVISOR).status_code == 200
    assert seen == ["Internal", "Restricted"]


# ---------- approval (the approve field) ----------

HELD = mcp_client.HELD


def test_write_without_approve_is_held_and_never_runs(app_with, store):
    client = app_with(call("close_complaint", complaint_id="CMP002", compensation_cad=0),
                      AIMessage(content="I will close CMP002. Send again with approve true."))
    body = ask(client, headers=SUPERVISOR).json()
    assert body == {"answer": "I will close CMP002. Send again with approve true.", "pending_actions": [
        {"tool": "close_complaint", "args": {"complaint_id": "CMP002", "compensation_cad": 0}}]}
    assert store.complaints["CMP002"]["status"] == "In Review"       # not run


def test_model_is_told_the_write_was_held(app_with):
    client = app_with(call("delete_account", customer_id="CUS001", account_id="ACC001"),
                      AIMessage(content="Needs approval."))
    ask(client, headers=SUPERVISOR)
    messages = complaint_module.agents["Supervisor"].get_state(
        {"configurable": {"thread_id": "EMP002:default"}}).values["messages"]
    assert HELD in messages[-2].text


def test_write_with_approve_runs(app_with, store):
    client = app_with(call("close_complaint", complaint_id="CMP002", compensation_cad=0),
                      AIMessage(content="CMP002 closed."))
    assert approve(client, headers=SUPERVISOR).json() == {"answer": "CMP002 closed.",
                                                          "pending_actions": []}
    assert store.complaints["CMP002"]["status"] == "Closed"


def test_reads_do_not_need_approval(app_with):
    client = app_with(call("get_complaint", complaint_id="CMP001"), AIMessage(content="CMP001 is Open."))
    assert ask(client).json() == {"answer": "CMP001 is Open.", "pending_actions": []}


# ---------- routes ----------

def test_token_is_required_and_actor_headers_are_not_enough(app_with):
    client = app_with(AIMessage(content="ok"))
    assert ask(client, headers={}).status_code == 401
    assert ask(client, "policy", headers={}).status_code == 401
    response = client.post("/agent/complaint/query", headers=SUPERVISOR, json={"question": "please help"})
    assert response.status_code == 401 and response.json()["error"]["message"] == "Missing bearer token."


def test_invalid_question_is_422(app_with):
    assert ask(app_with(), question="ab").status_code == 422


def test_agent_not_started_is_503():
    response = ask(TestClient(create_app(db=object(), service=object())))   # no lifespan
    assert response.status_code == 503 and "MCP server" in response.json()["error"]["message"]


def test_ai_api_down_is_503(app_with):
    response = ask(app_with(GoogleGenerativeAIError("unreachable")), "policy")
    assert response.status_code == 503 and response.json()["error"]["message"] == "AI API unavailable."


@pytest.mark.parametrize("failure", [
    McpError(ErrorData(code=CONNECTION_CLOSED, message="Connection closed")),   # died mid-call
    anyio.ClosedResourceError(),                                               # already gone
    anyio.BrokenResourceError(),
])
def test_mcp_server_stopping_while_running_is_503(app_with, monkeypatch, failure):
    async def server_gone(*args):
        raise failure
    monkeypatch.setattr("src.api.routers.agent.ask_complaint_agent", server_gone)
    response = ask(app_with())
    assert response.status_code == 503
    assert response.json()["error"] | {"correlation_id": None} == {
        "code": "DEPENDENCY_UNAVAILABLE", "message": "Agent tools (MCP server) unavailable.",
        "correlation_id": None, "retryable": True}


def test_lifespan_starts_real_mcp_server_and_both_agents():
    """Real stdio subprocesses: the app starts both servers and builds the agents."""
    with TestClient(create_app(db=object(), service=object())):
        assert set(complaint_module.agents) == {"Analyst", "Supervisor"}
        assert policy_module.agent is not None
    assert complaint_module.agents == {} and policy_module.agent is None   # closed on shutdown
