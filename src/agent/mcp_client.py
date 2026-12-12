"""Connects each agent to its own MCP server (pattern from the shared API file).

  complaint agent     -> complaint_server.py (customers, accounts, complaints)
  policy agent        -> policy_server.py    (search_policy)
  investigation agent -> no server: its tools ask the two agents above (investigation_agent.py);
                         the only agent with a route. Customers get a version with one tool.
  reviewer agent      -> no tools: checks each recommendation (reviewer_agent.py)
The investigation and reviewer agents are nodes of the review workflow (workflow.py).

At app startup: start both servers over stdio, load their tools, build the agents.
The MCP sessions stay open while the app runs, so tool calls reuse the two server processes.

Access control, in layers:
  1. Each role gets its own complaint agent with only the tools that role may use.
  2. `role` and `actor_id` come from the caller's JWT (the agent run's context),
     added to each tool call by `add_actor`. They are removed from the schema the model
     sees, so a question like "I'm a Supervisor" cannot change them.
     For a Customer, `customer_id` is hidden and filled in the same way, with their own ID,
     so a customer can only ever see or log their own complaints.
  3. The service checks every rule again (who may do what, the CAD 1,000 limit).
  4. A write tool only runs when a Supervisor approved it (an approved review); otherwise
     `add_actor` holds it (the server is never called) and it is returned as a pending action.
     Exception: create_complaint (intake) runs straight away; it only records an Open complaint.
"""
import copy
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.checkpoint.memory import InMemorySaver
from mcp.types import CallToolResult, TextContent

from src.agent import agent as complaint_agent
from src.agent import investigation_agent, policy_agent, reviewer_agent
from src.api.deps import Actor

load_dotenv()
ROOT = Path(__file__).resolve().parents[2]

from src.api.deps import CUSTOMER_ROLE

HIDDEN_ARGS = ("role", "actor_id")   # filled from the JWT, never by the model
CUSTOMER_HIDDEN_ARGS = HIDDEN_ARGS + ("customer_id",)   # a customer's tools: their own ID only


def stdio_server(module):
    return {
        "transport": "stdio",
        "command": sys.executable,                       # the same .venv Python
        "args": ["-m", module],
        "cwd": str(ROOT),                                # so `src.` imports and .env resolve
        "env": dict(os.environ),                         # same DB_PATH and keys as the app
    }


client = MultiServerMCPClient({
    "complaints": stdio_server("src.agent.complaint_server"),
    "policy": stdio_server("src.agent.policy_server"),
})

model = ChatGoogleGenerativeAI(model=os.getenv("AI_CHAT_MODEL", "gemini-3.5-flash-lite"),
                               api_key=os.getenv("AI_API_KEY", "not-set"))


HELD = ("Not done: this change needs a Supervisor's approval. Nothing was changed. "
        "It runs only when a Supervisor approves an investigation's recommendation.")


async def add_actor(request, handler):
    """Tool interceptor, runs before every MCP tool call:
    1. a complaint write without approval is held, not sent to the server (intake excepted);
    2. the caller's role and actor_id (and a Customer's own customer_id) are put into tools
       that take them, overwriting anything the model sent for those names."""
    actor = request.runtime.context
    needs_review = request.name in complaint_agent.WRITE_TOOLS and request.name not in complaint_agent.NO_REVIEW
    if needs_review and not actor.approve:
        actor.held.append({"tool": request.name, "args": request.args})
        return CallToolResult(content=[TextContent(type="text", text=HELD)])
    values = {"role": actor.role, "actor_id": actor.actor_id}
    if actor.role == CUSTOMER_ROLE:
        values["customer_id"] = actor.actor_id
    forced = {name: values[name] for name in actor_args.get(request.name, []) if name in values}
    if forced:
        request = request.override(args={**request.args, **forced})
    return await handler(request)


actor_args = {}   # tool name -> the hidden arguments it takes, e.g. ["role"]; filled at startup


def hide_actor_args(tool, hidden=HIDDEN_ARGS):
    """A copy of the tool whose schema (what the model sees) leaves out the hidden arguments."""
    schema = copy.deepcopy(tool.args_schema)
    for name in hidden:
        schema["properties"].pop(name, None)
    schema["required"] = [name for name in schema.get("required", []) if name not in hidden]
    return tool.model_copy(update={"args_schema": schema})


def build(tools, prompt, context):
    # The checkpointer is the conversation memory per session_id.
    return create_agent(model, tools=tools, context_schema=context,
                        checkpointer=InMemorySaver(), system_prompt=prompt)


async def load_tools(stack, server):
    """Open a session to one server (kept open by `stack`) and return its tools by name."""
    session = await stack.enter_async_context(client.session(server))
    loaded = await load_mcp_tools(session, tool_interceptors=[add_actor])
    actor_args.update({t.name: [a for a in CUSTOMER_HIDDEN_ARGS if a in t.args_schema["properties"]]
                       for t in loaded})
    return {t.name: t for t in loaded}


@asynccontextmanager
async def initialize_mcp(_app):
    """Runs as the FastAPI lifespan: before the first request, start both MCP servers and
    build the agents; on shutdown, close the servers."""
    try:
        async with AsyncExitStack() as stack:
            complaint_tools = await load_tools(stack, "complaints")
            policy_tools = await load_tools(stack, "policy")

            for role, tool_names in complaint_agent.TOOLS_BY_ROLE.items():
                customer = role == CUSTOMER_ROLE
                hidden = CUSTOMER_HIDDEN_ARGS if customer else HIDDEN_ARGS
                prompt = complaint_agent.CUSTOMER_PROMPT if customer else complaint_agent.PROMPT
                complaint_agent.agents[role] = build(
                    [hide_actor_args(complaint_tools[t], hidden) for t in tool_names],
                    prompt, complaint_agent.Caller)
            policy_agent.agent = build([hide_actor_args(policy_tools[t]) for t in policy_agent.TOOLS],
                                       policy_agent.PROMPT, Actor)
            investigation_agent.agent = build(investigation_agent.TOOLS, investigation_agent.PROMPT,
                                              investigation_agent.Investigation)
            investigation_agent.customer_agent = build(investigation_agent.CUSTOMER_TOOLS,
                                                       investigation_agent.CUSTOMER_PROMPT,
                                                       investigation_agent.Investigation)
            reviewer_agent.agent = build([], reviewer_agent.PROMPT, None)
            yield
    finally:
        complaint_agent.agents.clear()
        policy_agent.agent = None
        investigation_agent.agent = None
        investigation_agent.customer_agent = None
        reviewer_agent.agent = None
