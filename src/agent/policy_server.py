"""Policy MCP server (stdio): the policy agent's tool, search over the approved policy index.

Started by src/agent/mcp_client.py as a subprocess:  python -m src.agent.policy_server
Never print() here: stdout is the MCP channel.

`role` is filled in by mcp_client.py from the caller's actor headers and hidden from the
model: Analysts see Internal documents, Supervisors also see Restricted ones.
"""
import json
from functools import cache

from fastmcp import FastMCP

from src.api.routers.policy import ACCESS_LEVEL
from src.domain.models import Role
from src.rag.retrieval_service import default_service

mcp = FastMCP("policy")


@cache
def policies():
    """Built on first use, so starting the server is fast. Tests replace this."""
    return default_service()


@mcp.tool
def search_policy(query: str, role: Role) -> str:
    """Search approved, current bank policy (complaints, fees, escalation, approvals, AI and data rules).
    Pass the user's full question as a complete sentence, not keywords:
    the search matches meaning, and short keyword queries score too low to match.
    Returns passages, each with an evidence_ref to cite."""
    filters = {"access_label": ACCESS_LEVEL[Role(role).value]}   # Supervisor also sees Restricted
    found = policies().retrieve(query, filters=filters)
    if not found["results"]:
        return "No approved policy evidence found."
    return json.dumps([{"evidence_ref": r["evidence_ref"], "text": r["text"]} for r in found["results"]])


if __name__ == "__main__":
    mcp.run(transport="stdio", show_banner=False)
