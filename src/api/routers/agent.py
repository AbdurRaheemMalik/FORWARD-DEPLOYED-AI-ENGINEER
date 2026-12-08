"""NOT IN CONTRACT v2.2.0: two LangChain agents behind one router, tools from the MCP server.
POST /agent/complaint/query -> complaint agent; changes only run with "approve": true,
                               otherwise they come back as pending_actions
POST /agent/policy/query    -> policy agent
Who is asking comes from a signed JWT (Authorization: Bearer, see src/api/auth.py), not the
actor headers; the agents use that role, never one named in the question.
Routes only translate."""
from fastapi import APIRouter, Depends
from pydantic import Field

from src.agent.agent import ask_complaint_agent
from src.agent.policy_agent import ask_policy_agent
from src.api.auth import get_token_actor
from src.api.deps import Actor
from src.api.schemas import Strict

router = APIRouter(prefix="/agent", tags=["Agent"])
SessionId = Field("default", min_length=1, max_length=64)


class AgentQuestion(Strict):
    question: str = Field(min_length=3, max_length=500, pattern=r"\S")
    session_id: str = SessionId


class ComplaintQuestion(AgentQuestion):
    approve: bool = False   # true: a person has checked the change and allows it to run


@router.post("/complaint/query", operation_id="complaint_query")
async def complaint_query(body: ComplaintQuestion, actor: Actor = Depends(get_token_actor)):
    return await ask_complaint_agent(body.question, body.session_id, actor, body.approve)


@router.post("/policy/query", operation_id="policy_query")
async def policy_query(body: AgentQuestion, actor: Actor = Depends(get_token_actor)):
    return {"answer": await ask_policy_agent(body.question, body.session_id, actor)}
