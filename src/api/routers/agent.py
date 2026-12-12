"""NOT IN CONTRACT v2.2.0: the agent routes. The investigation agent is the only way in; it
asks the complaint and policy agents itself (they have no routes of their own).
POST /agent/investigation/query           -> starts the workflow (workflow.py, a LangGraph StateGraph)
    Analyst / Supervisor: investigation agent -> reviewer agent -> PAUSED for review
    Customer: their own complaints only (look up, log a new one); no policy, no recommendation
GET  /agent/reviews                       -> Supervisor: reviews, each with the reviewer agent's check
POST /agent/reviews/{review_id}/decision  -> Supervisor decides, which resumes the workflow:
                                             approve / reject / request_changes / escalate, with a rationale
Who is asking comes from a signed JWT (Authorization: Bearer, see src/api/auth.py), not the
actor headers; the agents use that role, never one named in the question.
Routes only translate."""
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import Field

from src.agent import workflow
from src.api.auth import get_token_actor
from src.api.deps import Actor
from src.api.schemas import Strict

router = APIRouter(prefix="/agent", tags=["Agent"])


class AgentQuestion(Strict):
    question: str = Field(min_length=3, max_length=500, pattern=r"\S")


@router.post("/investigation/query", operation_id="investigation_query")
async def investigation_query(body: AgentQuestion, actor: Actor = Depends(get_token_actor)):
    return await workflow.start(body.question, actor)


class Decision(Strict):
    decision: Literal["approve", "reject", "request_changes", "escalate"]
    rationale: str = Field(min_length=3, max_length=500, pattern=r"\S")   # why: always recorded


@router.get("/reviews", operation_id="list_reviews")
async def list_reviews(actor: Actor = Depends(get_token_actor)):
    return {"reviews": workflow.list_reviews(actor)}            # Supervisor only (403 otherwise)


@router.post("/reviews/{review_id}/decision", operation_id="decide_review")
async def decide_review(review_id: str, body: Decision, actor: Actor = Depends(get_token_actor)):
    return await workflow.decide(review_id, body.decision, body.rationale, actor)
