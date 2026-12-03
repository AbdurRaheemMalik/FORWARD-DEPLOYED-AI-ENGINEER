"""POST /agent/complaint/query and /agent/policy/query, offline: a scripted fake model
replaces Gemini; the tools, services and policy access filter are real."""
from types import SimpleNamespace

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_google_genai._common import GoogleGenerativeAIError
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.exc import OperationalError

import src.agent.agent as agent_module
import src.agent.policy_agent as policy_module
from src.services.complaint_service import ComplaintService
from tests.fakes import FakeDB, fake_repositories
from tests.api.test_policy import FakeStore, make_client  # noqa: F401 (fixture)


class ScriptedModel(GenericFakeChatModel):
    """Replies with the given messages in order; raises if given an exception."""
    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, *args, **kwargs):
        reply = next(self.messages)
        if isinstance(reply, Exception):
            raise reply
        self.messages = iter([reply, *self.messages])
        return super()._generate(*args, **kwargs)


COMPLAINT_TOOLS = [agent_module.get_customer, agent_module.get_accounts,
                   agent_module.get_complaint, agent_module.list_complaints]


def use_model(monkeypatch, *replies, module=agent_module):
    """Swap one agent's model (complaint agent by default) for scripted replies."""
    tools, context = ((COMPLAINT_TOOLS, agent_module.AgentContext) if module is agent_module
                      else ([policy_module.search_policy], policy_module.PolicyContext))
    agent = create_agent(ScriptedModel(messages=iter(replies)), tools=tools,
                         context_schema=context, checkpointer=InMemorySaver())
    monkeypatch.setattr(module, "agent", agent)


def call(tool, **args):
    return AIMessage(content="", tool_calls=[{"name": tool, "args": args, "id": "1"}])


def ask(client, route="complaint", headers=None, **body):
    return client.post(f"/agent/{route}/query", headers=headers, json={"question": "approval limits?", **body})


def test_agent_calls_real_service(make_client, monkeypatch):
    use_model(monkeypatch, call("get_customer", customer_id="CUS001"), AIMessage(content="Found."))
    response = ask(make_client())
    assert response.status_code == 200 and response.json() == {"answer": "Found."}


def test_agent_policy_access_is_analyst_only(make_client, monkeypatch):
    seen = []
    real = policy_module.search_policy.func

    def spy(query, runtime):
        seen.append(real(query, runtime))
        return seen[-1]

    monkeypatch.setattr(policy_module.search_policy, "func", spy)
    use_model(monkeypatch, call("search_policy", query="approval limits"), AIMessage(content="ok"),
              module=policy_module)
    # Even a Supervisor header is ignored: the route no longer reads actor headers.
    assert ask(make_client(), "policy", headers={"X-Actor-Role": "Supervisor"}).status_code == 200
    [result] = seen
    assert "KB-002" not in result and "KB-001" in result


def tool_result(tool, store, **args):
    """Run one tool directly against the real service over the fake store."""
    service = ComplaintService(FakeDB(store), fake_repositories(store))
    runtime = SimpleNamespace(context=agent_module.AgentContext(service))
    return tool.func(runtime=runtime, **args)


@pytest.mark.parametrize("tool, arg, good, message_bad_format, message_missing", [
    (agent_module.get_customer, "customer_id", "cus001",
     "'CUS1' is not a valid customer ID.", "No customer found with ID CUS999."),
    (agent_module.get_complaint, "complaint_id", "cmp001",
     "'CUS1' is not a valid complaint ID.", "No complaint found with ID CUS999."),
    (agent_module.get_accounts, "customer_id", "cus001",
     "'CUS1' is not a valid customer ID.", "Cannot list accounts: no customer found with ID CUS999."),
])
def test_lookup_tools_give_specific_errors(store, tool, arg, good, message_bad_format, message_missing):
    assert "CUS001" in tool_result(tool, store, **{arg: good})          # lowercase accepted
    assert tool_result(tool, store, **{arg: "cus1"}).startswith(message_bad_format)
    missing = "CUS999" if arg == "customer_id" else "CMP999"
    assert tool_result(tool, store, **{arg: missing}) == message_missing.replace("CUS999", missing)


@pytest.mark.parametrize("tool, arg, value, expected", [
    (agent_module.get_customer, "customer_id", "CUS001", "The customer database is unavailable"),
    (agent_module.get_complaint, "complaint_id", "CMP001", "The complaint database is unavailable"),
    (agent_module.get_accounts, "customer_id", "CUS001", "The account database is unavailable"),
])
def test_lookup_tools_report_database_down(tool, arg, value, expected):
    def down(*args):
        raise OperationalError("SELECT", {}, Exception("unreachable"))
    service = SimpleNamespace(get_customer=down, get_complaint=down, get_accounts=down)
    runtime = SimpleNamespace(context=agent_module.AgentContext(service))
    assert tool.func(runtime=runtime, **{arg: value}).startswith(expected)


def test_list_complaints_tool_filters_and_returns_summaries_only(store):
    result = tool_result(agent_module.list_complaints, store, category="Fees", status="Open")
    assert result.startswith("1 complaints") and "CMP001" in result and "CMP002" not in result
    assert "complaint_text" not in result and "summary" not in result
    assert tool_result(agent_module.list_complaints, store, category="Digital Banking") == "No complaints match."


def test_invalid_question_is_422_and_no_headers_needed(make_client, monkeypatch):
    client = make_client()
    assert ask(client, question="ab").status_code == 422
    use_model(monkeypatch, AIMessage(content="ok"))
    assert client.post("/agent/complaint/query", json={"question": "abc"}).status_code == 200


def test_ai_api_down_is_503(make_client, monkeypatch):
    use_model(monkeypatch, GoogleGenerativeAIError("unreachable"))
    response = ask(make_client())
    assert response.status_code == 503 and response.json()["error"]["message"] == "AI API unavailable."


def test_complaint_agent_has_no_policy_tool():
    assert "search_policy" not in [t.name for t in COMPLAINT_TOOLS]
    assert not hasattr(agent_module, "search_policy")


def test_policy_ai_api_down_is_503(make_client, monkeypatch):
    use_model(monkeypatch, GoogleGenerativeAIError("unreachable"), module=policy_module)
    assert ask(make_client(), "policy").status_code == 503
