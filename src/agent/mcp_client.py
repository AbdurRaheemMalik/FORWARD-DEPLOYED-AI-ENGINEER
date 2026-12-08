"""Connects each agent to its own MCP server (pattern from the shared API file).

  complaint agent -> complaint_server.py (customers, accounts, complaints)
  policy agent    -> policy_server.py    (search_policy)

At app startup: start both servers over stdio, load their tools, build the agents.
The MCP sessions stay open while the app runs, so tool calls reuse the two server processes.

Access control, in layers:
  1. Each role gets its own complaint agent with only the tools that role may use.
  2. `role` and `actor_id` come from the caller's actor headers (the agent run's context),
     added to each tool call by `add_actor`. They are removed from the schema the model
     sees, so a question like "I'm a Supervisor" cannot change them.
  3. The service checks every rule again (who may do what, the CAD 1,000 limit).
  4. A write tool only runs when the request says approve: true; otherwise `add_actor` holds
     it (the server is never called) and the agent returns it as a pending action.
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
from src.agent import policy_agent
from src.api.deps import Actor

load_dotenv()
ROOT = Path(__file__).resolve().parents[2]

HIDDEN_ARGS = ("role", "actor_id")   # filled from the actor headers, never by the model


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


HELD = ("Not done yet: this change needs approval. Nothing was changed. "
        "Send the request again with approve set to true to make it.")


async def add_actor(request, handler):
    """Tool interceptor, runs before every MCP tool call:
    1. a complaint write without approval is held, not sent to the server;
    2. the caller's role and actor_id are put into tools that take them
       (overwriting anything the model sent for those names)."""
    actor = request.runtime.context
    if request.name in complaint_agent.WRITE_TOOLS and not actor.approve:
        actor.held.append({"tool": request.name, "args": request.args})
        return CallToolResult(content=[TextContent(type="text", text=HELD)])
    hidden = actor_args.get(request.name)
    if hidden:
        values = {"role": actor.role, "actor_id": actor.actor_id}
        request = request.override(args={**request.args, **{name: values[name] for name in hidden}})
    return await handler(request)


actor_args = {}   # tool name -> the hidden arguments it takes, e.g. {"role"}; filled at startup


def hide_actor_args(tool):
    """A copy of the tool whose schema (what the model sees) has no role or actor_id."""
    schema = copy.deepcopy(tool.args_schema)
    for name in HIDDEN_ARGS:
        schema["properties"].pop(name, None)
    schema["required"] = [name for name in schema.get("required", []) if name not in HIDDEN_ARGS]
    return tool.model_copy(update={"args_schema": schema})


def build(tools, tool_names, prompt, context):
    # The checkpointer is the conversation memory per session_id.
    return create_agent(model, tools=[tools[name] for name in tool_names], context_schema=context,
                        checkpointer=InMemorySaver(), system_prompt=prompt)


async def load_tools(stack, server):
    """Open a session to one server (kept open by `stack`) and return its tools by name."""
    session = await stack.enter_async_context(client.session(server))
    loaded = await load_mcp_tools(session, tool_interceptors=[add_actor])
    actor_args.update({t.name: [a for a in HIDDEN_ARGS if a in t.args_schema["properties"]]
                       for t in loaded})
    return {t.name: hide_actor_args(t) for t in loaded}


@asynccontextmanager
async def initialize_mcp(_app):
    """Runs as the FastAPI lifespan: before the first request, start both MCP servers and
    build the agents; on shutdown, close the servers."""
    try:
        async with AsyncExitStack() as stack:
            complaint_tools = await load_tools(stack, "complaints")
            policy_tools = await load_tools(stack, "policy")

            for role, tool_names in complaint_agent.TOOLS_BY_ROLE.items():
                complaint_agent.agents[role] = build(complaint_tools, tool_names, complaint_agent.PROMPT,
                                                     complaint_agent.Caller)
            policy_agent.agent = build(policy_tools, policy_agent.TOOLS, policy_agent.PROMPT, Actor)
            yield
    finally:
        complaint_agent.agents.clear()
        policy_agent.agent = None
