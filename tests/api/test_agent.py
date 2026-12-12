"""Complaint and policy agents, and their two MCP servers' tools.

Offline: a scripted fake model replaces Gemini, and the MCP server runs in-memory (same
code as the stdio subprocess, no process start). The app's real lifespan builds the agents,
so the role interceptor, hidden arguments and the approval hold are all the real ones.
One test starts the real stdio subprocess.
"""
import asyncio
from functools import cache
from types import SimpleNamespace

import anyio
import jwt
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
import src.agent.investigation_agent as investigation_module
import src.agent.policy_server as policy_server
import src.agent.mcp_client as mcp_client
import src.agent.policy_agent as policy_module
import src.agent.reviewer_agent as reviewer_module
import src.agent.workflow as workflow
from fastapi.security import HTTPAuthorizationCredentials

from src.api.auth import get_token_actor, make_token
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
        self.seen_tools.update({t.name: t.args for t in tools})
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


@cache
def token_for(actor_id, role):
    """One token per person, like one sign-in: the same session across a test's requests."""
    return make_token(actor_id, role)


def bearer(actor):
    """The agent routes take a signed token; ANALYST/SUPERVISOR say whose ({} = no token)."""
    if not actor:
        return {}
    return {"Authorization": "Bearer " + token_for(actor["X-Actor-Id"], actor["X-Actor-Role"])}


def thread_of(actor):
    """The memory key the agents use: employee ID + the token's session ID."""
    sid = jwt.decode(token_for(actor["X-Actor-Id"], actor["X-Actor-Role"]), options={"verify_signature": False})["sid"]
    return {"configurable": {"thread_id": f"{actor['X-Actor-Id']}:{sid}"}}


def ask(client, headers=ANALYST, **body):
    """The only agent route: POST /agent/investigation/query."""
    return client.post("/agent/investigation/query", headers=bearer(headers),
                       json={"question": "please help", **body})


def actor_of(headers):
    return get_token_actor(HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=token_for(headers["X-Actor-Id"], headers["X-Actor-Role"])))


def ask_agent(client, name="complaint", headers=ANALYST, question="please help"):
    """The complaint and policy agents have no route (the investigation agent asks them), so
    these tests call them directly, on the running app's event loop."""
    ask_fn = {"complaint": complaint_module.ask_complaint_agent, "policy": policy_module.ask_policy_agent}[name]
    return client.portal.call(ask_fn, question, actor_of(headers))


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
        ask_agent(client, name, headers=headers)      # the model gets its tool schemas when it runs
    seen = client.model.seen_tools
    assert {"close_complaint", "update_balance", "search_policy"} <= set(seen)
    assert all("role" not in args and "actor_id" not in args for args in seen.values())


def test_tools_depend_on_role(app_with):
    app_with(AIMessage(content="ok"))
    analyst_tools = set(complaint_module.TOOLS_BY_ROLE["Analyst"])
    assert "close_complaint" not in analyst_tools and "delete_account" not in analyst_tools
    assert {"close_complaint", "delete_account"} <= set(complaint_module.TOOLS_BY_ROLE["Supervisor"])


def test_role_comes_from_the_token_not_the_model(monkeypatch):
    """The model claims Supervisor and EMP999; the interceptor puts the caller's own back."""
    class Request(SimpleNamespace):
        def override(self, **changes):
            return Request(**{**vars(self), **changes})

    sent = []

    async def server(request):
        sent.append(request.args)

    monkeypatch.setitem(mcp_client.actor_args, "update_balance", ["role", "actor_id"])
    caller = complaint_module.Caller("EMP001", "Analyst", approve=True)
    request = Request(name="update_balance", runtime=SimpleNamespace(context=caller),
                      args={"amount_cad": 5000, "role": "Supervisor", "actor_id": "EMP999"})
    asyncio.run(mcp_client.add_actor(request, server))
    assert sent == [{"amount_cad": 5000, "role": "Analyst", "actor_id": "EMP001"}]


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
    ask_agent(client, "policy")
    ask_agent(client, "policy", headers=SUPERVISOR)
    assert seen == ["Internal", "Restricted"]


# ---------- customers: their own complaints and accounts only ----------

CUSTOMER = {"X-Actor-Id": "CUS001", "X-Actor-Role": "Customer"}


def test_customer_tools_are_read_and_intake_only(app_with):
    app_with()
    assert set(complaint_module.TOOLS_BY_ROLE["Customer"]) == {
        "get_customer", "get_accounts", "list_complaints", "create_complaint"}


def test_customer_model_never_sees_customer_id(app_with):
    """A customer's investigation agent has one tool; its complaint agent has four, none with customer_id."""
    client = app_with(call("ask_complaint_agent", question="List my complaints"),
                      AIMessage(content="You have 2 complaints."), AIMessage(content="You have 2 complaints."))
    assert ask(client, headers=CUSTOMER).status_code == 200
    seen = client.model.seen_tools
    assert set(seen) == {"ask_complaint_agent", *complaint_module.TOOLS_BY_ROLE["Customer"]}
    assert all("customer_id" not in args and "role" not in args for args in seen.values())


def test_customer_logs_a_complaint_under_their_own_id(app_with, store):
    """The model names another customer; the interceptor puts the signed-in customer's ID back."""
    client = app_with(call("ask_complaint_agent", question="Log: charged twice for one transfer"),   # investigation
                      call("create_complaint", customer_id="CUS999", category="Fees", priority="Low",
                           channel="Web", complaint_text="Charged twice for one transfer."),          # complaint agent
                      AIMessage(content="Logged."),                                                 # complaint agent
                      AIMessage(content="Your complaint is logged; staff will review it."))         # investigation
    before = len(store.complaints)
    body = ask(client, headers=CUSTOMER).json()
    assert body == {"answer": "Your complaint is logged; staff will review it.", "review": None}
    assert len(store.complaints) == before + 1
    new = max(store.complaints.values(), key=lambda c: c["complaint_id"])
    assert new["customer_id"] == "CUS001" and new["status"] == "Open"


def test_customer_cannot_review(app_with):
    client = app_with()
    for response in (client.get("/agent/reviews", headers=bearer(CUSTOMER)),
                     decide(client, headers=CUSTOMER)):
        assert response.status_code == 403 and response.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_customer_cannot_use_contract_routes(app_with):
    """The actor-header routes stay staff only: a customer ID there is a 401."""
    response = app_with().get("/complaints/CMP001", headers={
        "X-Actor-Id": "CUS001", "X-Actor-Role": "Customer", "X-Actor-Type": "human"})
    assert response.status_code == 401


# ---------- approval: AI writes are held until a Supervisor approves a review ----------

HELD = mcp_client.HELD


def test_write_is_held_and_never_runs(app_with, store):
    client = app_with(call("close_complaint", complaint_id="CMP002", compensation_cad=0),
                      AIMessage(content="Closing CMP002 needs a Supervisor's approval."))
    body = ask_agent(client, headers=SUPERVISOR)
    assert body == {"answer": "Closing CMP002 needs a Supervisor's approval.", "pending_actions": [
        {"tool": "close_complaint", "args": {"complaint_id": "CMP002", "compensation_cad": 0}}]}
    assert store.complaints["CMP002"]["status"] == "In Review"       # not run


def test_model_is_told_the_write_was_held(app_with):
    client = app_with(call("delete_account", customer_id="CUS001", account_id="ACC001"),
                      AIMessage(content="Needs approval."))
    ask_agent(client, headers=SUPERVISOR)
    messages = complaint_module.agents["Supervisor"].get_state(thread_of(SUPERVISOR)).values["messages"]
    assert HELD in messages[-2].text


def test_logging_a_complaint_runs_without_review(app_with, store):
    """Intake only records a complaint (Open); every other write still waits for review."""
    client = app_with(call("create_complaint", customer_id="CUS001", category="Fees", priority="Low",
                           channel="Phone", complaint_text="Charged twice for one transfer."),
                      AIMessage(content="Logged."))
    before = len(store.complaints)
    assert ask_agent(client) == {"answer": "Logged.", "pending_actions": []}
    assert len(store.complaints) == before + 1
    new = max(store.complaints.values(), key=lambda c: c["complaint_id"])
    assert new["status"] == "Open" and new["customer_id"] == "CUS001"


def test_get_complaint_shows_what_the_customer_said(store):
    """complaint_text is returned as the contract's summary, so an investigation can read it."""
    store.complaints["CMP001"]["complaint_text"] = "Charged a 45 CAD fee I never agreed to."
    found = complaint_server.get_complaint.fn(complaint_id="CMP001")
    assert '"summary": "Charged a 45 CAD fee I never agreed to."' in found
    assert "complaint_text" not in found                       # only contract field names


def test_approve_is_not_a_request_field(app_with):
    assert ask(app_with(), approve=True).status_code == 422


def test_session_comes_from_the_token(app_with):
    """Same token: the conversation continues. New token: a new conversation. No session_id is sent."""
    client = app_with(AIMessage(content="first"), AIMessage(content="second"), AIMessage(content="fresh"))
    ask_agent(client)
    ask_agent(client)
    assert len(complaint_module.agents["Analyst"].get_state(thread_of(ANALYST)).values["messages"]) == 4
    new_sign_in = get_token_actor(HTTPAuthorizationCredentials(scheme="Bearer", credentials=make_token("EMP001", "Analyst")))
    client.portal.call(complaint_module.ask_complaint_agent, "please help", new_sign_in)
    assert len(complaint_module.agents["Analyst"].get_state(thread_of(ANALYST)).values["messages"]) == 4
    assert ask(client, session_id="mine").status_code == 422         # no longer an input


def test_reads_do_not_need_approval(app_with):
    client = app_with(call("get_complaint", complaint_id="CMP001"), AIMessage(content="CMP001 is Open."))
    assert ask_agent(client) == {"answer": "CMP001 is Open.", "pending_actions": []}


# ---------- investigation agent (coordinator) ----------

RECOMMENDATION = dict(complaint_id="CMP002", verified_facts=["CMP002 is In Review"],
                      policy_evidence=["Fee refunds need review [KB-001#c001]"], citations=["KB-001#c001"],
                      analysis="Fits policy.", proposed_action="Close with no compensation",
                      confidence_and_limits="Medium; card records not checked",
                      draft_response="Dear customer, we have reviewed your complaint ...")


@pytest.fixture(autouse=True)
def no_reviews():
    workflow.reviews.clear()


def investigate(client, headers=ANALYST):
    """The workflow: investigation agent (-> complaint agent, policy agent, submit_recommendation)
    -> reviewer agent's check -> paused. One scripted model plays every agent, in order."""
    return ask(client, headers=headers).json()


INVESTIGATION = [
    call("ask_complaint_agent", question="Get CMP002 and its history"),     # investigation
    call("get_complaint", complaint_id="CMP002"),                            # complaint agent
    AIMessage(content="CMP002 is In Review."),                               # complaint agent
    call("ask_policy_agent", question="Policy on fee complaints?"),         # investigation
    AIMessage(content="Fee refunds need review [KB-001#c001]."),             # policy agent
    call("submit_recommendation", **RECOMMENDATION),                         # investigation
    AIMessage(content="Recommendation is waiting for Supervisor review."),  # investigation
    AIMessage(content="- Action follows from the facts.\n- No promises."),  # reviewer agent
]


def test_investigation_delegates_then_pauses_for_review(app_with, store):
    body = investigate(app_with(*INVESTIGATION))
    assert body["answer"] == "Recommendation is waiting for Supervisor review."
    assert body["review"] == {
        "review_id": "R001", "status": "Pending review", "submitted_by": "EMP001",
        "recommendation": RECOMMENDATION, "reviewer_check": "- Action follows from the facts.\n- No promises.",
        "changes_requested": None, "decision": None, "next_step": None, "action_result": None}
    assert workflow.graph.get_state(workflow.reviews["R001"]).next == ("human_review",)   # interrupt()
    assert store.complaints["CMP002"]["status"] == "In Review"                  # nothing changed
    # The helpers' memory is separate from the Analyst's own complaint chat.
    assert complaint_module.agents["Analyst"].get_state(thread_of(ANALYST)).values == {}


def test_investigation_cannot_cite_what_the_policy_agent_did_not_give(app_with):
    client = app_with(
        call("ask_policy_agent", question="Policy on fee complaints?"),         # investigation
        AIMessage(content="Fee refunds need review [KB-001#c001]."),             # policy agent
        call("submit_recommendation", **{**RECOMMENDATION, "citations": ["KB-009#c009"]}),
        AIMessage(content="Could not submit."))                                  # investigation
    assert ask(client).json()["review"] is None


def test_investigation_with_gaps_does_not_recommend(app_with):
    client = app_with(call("ask_complaint_agent", question="Get CMP999"),
                      AIMessage(content="No complaint found with ID CMP999."),
                      AIMessage(content="Missing: CMP999 does not exist. Please confirm the ID."))
    body = ask(client).json()
    assert body == {"answer": "Missing: CMP999 does not exist. Please confirm the ID.",
                    "review": None}


def test_investigation_cannot_change_anything(app_with, store):
    """Even if the complaint agent tries a write, it is held: the coordinator never approves."""
    client = app_with(call("ask_complaint_agent", question="Close CMP002"),
                      call("close_complaint", complaint_id="CMP002"),
                      AIMessage(content="Held for approval."),
                      AIMessage(content="I cannot close it; a Supervisor decides."))
    assert ask(client, headers=SUPERVISOR).json()["review"] is None
    assert store.complaints["CMP002"]["status"] == "In Review"


# ---------- reviewer agent + Supervisor decision ----------

def decide(client, headers=SUPERVISOR, review_id="R001", **body):
    return client.post(f"/agent/reviews/{review_id}/decision", headers=bearer(headers),
                       json={"decision": "approve", "rationale": "Matches KB-001.", **body})


def test_supervisor_sees_the_review_and_decides(app_with, store):
    client = app_with(*INVESTIGATION)
    investigate(client)
    reviews = client.get("/agent/reviews", headers=bearer(SUPERVISOR)).json()["reviews"]
    assert [r["review_id"] for r in reviews] == ["R001"]
    body = decide(client, decision="reject").json()
    assert body["status"] == "Decided" and body["decision"]["decided_by"] == "EMP002"
    assert body["decision"]["decision"] == "reject" and body["decision"]["rationale"] == "Matches KB-001."
    assert body["next_step"] == workflow.NEXT_STEP["reject"]
    assert body["action_result"] is None                                        # nothing run
    assert store.complaints["CMP002"]["status"] == "In Review"
    assert decide(client).status_code == 409                                    # decided once only


def test_approved_review_carries_out_the_action(app_with, store):
    """Only a Supervisor's approve lets the AI's change run, as that Supervisor."""
    client = app_with(*INVESTIGATION,
                      call("close_complaint", complaint_id="CMP002"),           # complaint agent
                      AIMessage(content="CMP002 closed."))                      # complaint agent
    investigate(client)
    body = decide(client).json()
    assert body["status"] == "Decided" and body["action_result"] == "CMP002 closed."
    assert store.complaints["CMP002"]["status"] == "Closed"


def test_request_changes_sends_it_back_to_investigation(app_with):
    """The loop: request_changes -> investigate again (with the rationale) -> check -> paused."""
    client = app_with(*INVESTIGATION,
                      call("ask_policy_agent", question="Policy on card disputes?"),           # investigation
                      AIMessage(content="Disputes need card records [KB-001#c001]."),         # policy agent
                      call("submit_recommendation", **{**RECOMMENDATION, "proposed_action": "Keep In Review"}),
                      AIMessage(content="Resubmitted."),                                       # investigation
                      AIMessage(content="- Looks complete."))                                  # reviewer agent
    investigate(client)
    body = decide(client, decision="request_changes", rationale="Check the card records.").json()
    assert body["status"] == "Pending review" and body["decision"] is None      # paused again
    assert body["changes_requested"] == "Check the card records."
    assert body["recommendation"]["proposed_action"] == "Keep In Review"
    assert body["reviewer_check"] == "- Looks complete."


def test_decision_after_a_failed_step_is_not_used_to_finish_it(app_with):
    """The reviewer agent fails mid-resume (AI API down): the next decision is refused (409),
    the run is finished, and the Supervisor must read the new recommendation before deciding."""
    client = app_with(*INVESTIGATION,
                      call("ask_policy_agent", question="Policy on card disputes?"),           # investigation
                      AIMessage(content="Disputes need card records [KB-001#c001]."),         # policy agent
                      call("submit_recommendation", **{**RECOMMENDATION, "proposed_action": "Keep In Review"}),
                      AIMessage(content="Resubmitted."),                                       # investigation
                      GoogleGenerativeAIError("unreachable"),                                  # reviewer agent
                      AIMessage(content="- Looks complete."))                                  # reviewer (retry)
    investigate(client)
    assert decide(client, decision="request_changes", rationale="Check the card records.").status_code == 503
    review = client.get("/agent/reviews", headers=bearer(SUPERVISOR)).json()["reviews"][0]
    assert review["status"] == "Interrupted by an error"
    assert decide(client, decision="reject").status_code == 409                 # not used as a resume
    review = client.get("/agent/reviews", headers=bearer(SUPERVISOR)).json()["reviews"][0]
    assert review["status"] == "Pending review" and review["decision"] is None
    assert review["recommendation"]["proposed_action"] == "Keep In Review"


def test_only_a_supervisor_reviews(app_with):
    client = app_with(*INVESTIGATION)
    investigate(client)
    assert client.get("/agent/reviews", headers=bearer(ANALYST)).status_code == 403
    assert decide(client, headers=ANALYST).status_code == 403
    assert client.get("/agent/reviews").status_code == 401                     # no token


def test_supervisor_cannot_review_their_own_investigation(app_with):
    client = app_with(*INVESTIGATION)
    investigate(client, headers=SUPERVISOR)
    response = decide(client)
    assert response.status_code == 403 and "your own" in response.json()["error"]["message"]


def test_decision_needs_a_valid_choice_rationale_and_review(app_with):
    client = app_with(*INVESTIGATION)
    investigate(client)
    assert decide(client, decision="maybe").status_code == 422
    assert decide(client, rationale="").status_code == 422
    assert decide(client, review_id="R999").status_code == 404


# ---------- routes ----------

def test_token_is_required_and_actor_headers_are_not_enough(app_with):
    client = app_with(AIMessage(content="ok"))
    assert ask(client, headers={}).status_code == 401
    response = client.post("/agent/investigation/query", headers=SUPERVISOR, json={"question": "please help"})
    assert response.status_code == 401 and response.json()["error"]["message"] == "Missing bearer token."


def test_investigation_is_the_only_way_in(app_with):
    """The complaint and policy agents have no routes: the investigation agent asks them."""
    client = app_with()
    for path in ("/agent/complaint/query", "/agent/policy/query"):
        assert client.post(path, headers=bearer(ANALYST), json={"question": "please help"}).status_code == 404


def test_invalid_question_is_422(app_with):
    assert ask(app_with(), question="ab").status_code == 422


def test_agent_not_started_is_503():
    response = ask(TestClient(create_app(db=object(), service=object())))   # no lifespan
    assert response.status_code == 503 and "MCP server" in response.json()["error"]["message"]


def test_ai_api_down_is_503(app_with):
    response = ask(app_with(GoogleGenerativeAIError("unreachable")))
    assert response.status_code == 503 and response.json()["error"]["message"] == "AI API unavailable."


@pytest.mark.parametrize("failure", [
    McpError(ErrorData(code=CONNECTION_CLOSED, message="Connection closed")),   # died mid-call
    anyio.ClosedResourceError(),                                               # already gone
    anyio.BrokenResourceError(),
])
def test_mcp_server_stopping_while_running_is_503(app_with, monkeypatch, failure):
    async def server_gone(*args):
        raise failure
    monkeypatch.setattr(investigation_module, "ask_investigation_agent", server_gone)
    response = ask(app_with())
    assert response.status_code == 503
    assert response.json()["error"] | {"correlation_id": None} == {
        "code": "DEPENDENCY_UNAVAILABLE", "message": "Agent tools (MCP server) unavailable.",
        "correlation_id": None, "retryable": True}


def test_lifespan_starts_real_mcp_server_and_both_agents():
    """Real stdio subprocesses: the app starts both servers and builds the agents."""
    with TestClient(create_app(db=object(), service=object())):
        assert set(complaint_module.agents) == {"Analyst", "Supervisor", "Customer"}
        assert policy_module.agent is not None and investigation_module.agent is not None
        assert investigation_module.customer_agent is not None
        assert reviewer_module.agent is not None
    assert complaint_module.agents == {} and policy_module.agent is None   # closed on shutdown
    assert investigation_module.agent is None and investigation_module.customer_agent is None
    assert reviewer_module.agent is None
