"""T-004 search_policy: POST /policy/query (spec §5.1, §7, §8). Routes only translate;
the retrieval service filters and ranks."""
from fastapi import APIRouter, Depends, Request

from src.api.deps import Actor, get_actor
from src.api.schemas import PolicyQueryRequest, PolicyQueryResponse
from src.rag.retrieval_service import default_service

router = APIRouter(prefix="/policy")

# RAG-ACC-01/04: access comes from the authenticated role, never from the request body.
ACCESS_LEVEL = {"Analyst": "Internal", "Supervisor": "Restricted"}


def get_retrieval(request: Request):
    """The real service is built on first use, so tests and app start-up need no index."""
    if request.app.state.retrieval is None:
        request.app.state.retrieval = default_service()
    return request.app.state.retrieval


@router.post("/query", response_model=PolicyQueryResponse, operation_id="search_policy",
             tags=["Read tools"])
def search_policy(body: PolicyQueryRequest, actor: Actor = Depends(get_actor),
                  retrieval=Depends(get_retrieval)):
    filters = body.filters.model_dump(mode="json", exclude_none=True) if body.filters else {}
    filters["access_label"] = ACCESS_LEVEL[actor.role]
    found = retrieval.retrieve(body.query, body.top_k, filters)
    return {"query": body.query,
            "evidence_status": found["evidence_status"],
            "results": [{**r["metadata"], "evidence_ref": r["evidence_ref"], "text": r["text"],
                         "score": r["score"]} for r in found["results"]],
            "conflicts": found["conflicts"],
            "filtered_out": found["filtered_out"]}
