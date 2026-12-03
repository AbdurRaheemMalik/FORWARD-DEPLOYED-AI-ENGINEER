"""NOT IN CONTRACT v2.2.0: two LangChain agents behind one router.
POST /agent/complaint/query -> complaint agent (customers, accounts, complaints)
POST /agent/policy/query    -> policy agent (approved policy, Analyst access)
No actor headers. Routes only translate; the services come from app state."""
from fastapi import APIRouter, Depends
from pydantic import Field

from src.agent.agent import ask_complaint_agent
from src.agent.policy_agent import ask_policy_agent
from src.api.deps import get_service
from src.api.routers.policy import get_retrieval
from src.api.schemas import Strict

router = APIRouter(prefix="/agent", tags=["Agent"])


class AgentQuestion(Strict):
    question: str = Field(min_length=3, max_length=500, pattern=r"\S")
    session_id: str = Field("default", min_length=1, max_length=64)


@router.post("/complaint/query", operation_id="complaint_query")
def complaint_query(body: AgentQuestion, service=Depends(get_service)):
    return {"answer": ask_complaint_agent(body.question, service, body.session_id)}


@router.post("/policy/query", operation_id="policy_query")
def policy_query(body: AgentQuestion, retrieval=Depends(get_retrieval)):
    return {"answer": ask_policy_agent(body.question, retrieval, body.session_id)}
