import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from src.agent import agent as complaint_agent
from src.agent import investigation_agent, reviewer_agent
from src.api.deps import Actor
from src.api.errors import ApiError

NEXT_STEP = {
    "approve": "The proposed action was carried out (see action_result); the Analyst sends "
               "the draft response.",
    "reject": "The proposed action is not taken; the complaint stays as it is.",
    "escalate": "The complaint is escalated for a higher level of review.",
}


class State(TypedDict, total=False):
    question: str
    actor: dict
    answer: str
    recommendation: dict | None
    reviewer_check: str
    changes_requested: str | None
    decision: dict | None
    action_result: str | None


# ---------- nodes ----------

async def investigate(state):
    question = state["question"]
    previous = state.get("decision")
    if previous:   # back here because a Supervisor requested changes
        question += (f"\nA Supervisor requested changes: {previous['rationale']} "
                     "Investigate again and submit a new recommendation.")
    result = await investigation_agent.ask_investigation_agent(question, Actor(**state["actor"]))
    return {"answer": result["answer"], "recommendation": result["recommendation"],
            "changes_requested": previous["rationale"] if previous else None, "decision": None}


async def check(state):
    return {"reviewer_check": await reviewer_agent.check(state["recommendation"])}


def human_review(state):
    # Pauses here. When resumed, interrupt() returns the Supervisor's decision.
    decision = interrupt({"recommendation": state["recommendation"],
                          "reviewer_check": state["reviewer_check"]})
    return {"decision": decision}


async def apply(state):
    decision, recommendation = state["decision"], state["recommendation"]
    supervisor = Actor(decision["decided_by"], "Supervisor", "human", f"approved:{uuid.uuid4().hex}")
    result = await complaint_agent.ask_complaint_agent(
        f"Carry out this approved action for {recommendation['complaint_id']}, and nothing "
        f"else: {recommendation['proposed_action']}", supervisor, approve=True)
    return {"action_result": result["answer"]}


# ---------- edges ----------

def after_investigate(state):
    return "check" if state.get("recommendation") else END


def after_review(state):
    return {"approve": "apply", "request_changes": "investigate"}.get(state["decision"]["decision"], END)


builder = StateGraph(State)
builder.add_node("investigate", investigate)
builder.add_node("check", check)
builder.add_node("human_review", human_review)
builder.add_node("apply", apply)
builder.add_edge(START, "investigate")
builder.add_conditional_edges("investigate", after_investigate, ["check", END])
builder.add_edge("check", "human_review")                     # always: review cannot be skipped
builder.add_conditional_edges("human_review", after_review, ["apply", "investigate", END])
builder.add_edge("apply", END)
graph = builder.compile(checkpointer=InMemorySaver())

reviews = {}
PAUSED = ("human_review",)   # the graph's next step while it waits for the Supervisor



def _view(review_id):
    snapshot = graph.get_state(reviews[review_id])
    state, decision = snapshot.values, snapshot.values.get("decision")
    if snapshot.next == PAUSED:
        status = "Pending review"
    elif snapshot.next:
        status = "Interrupted by an error"   # finished by the next decide()
    else:
        status = "Decided" if decision else "No new recommendation"
    return {"review_id": review_id, "status": status, "submitted_by": state["actor"]["actor_id"],
            "recommendation": state.get("recommendation"), "reviewer_check": state.get("reviewer_check"),
            "changes_requested": state.get("changes_requested"), "decision": decision,
            "next_step": NEXT_STEP.get(decision["decision"]) if decision else None,
            "action_result": state.get("action_result")}


async def start(question, actor):
    """Run the workflow for one question. If it pauses for review, it gets a review ID."""
    thread = {"configurable": {"thread_id": uuid.uuid4().hex}}
    state = await graph.ainvoke({"question": question, "actor": asdict(actor)}, thread)
    if not graph.get_state(thread).next:
        return {"answer": state["answer"], "review": None}
    review_id = f"R{len(reviews) + 1:03d}"
    reviews[review_id] = thread
    return {"answer": state["answer"], "review": _view(review_id)}


def _supervisor_only(actor):
    if actor.role != "Supervisor":
        raise ApiError(403, "FORBIDDEN_ROLE", "Only a Supervisor can review recommendations.")


def list_reviews(actor):
    _supervisor_only(actor)
    return [_view(review_id) for review_id in reviews]


async def decide(review_id, decision, rationale, actor):
    """Resume the paused workflow with the Supervisor's decision (who, when, why)."""
    _supervisor_only(actor)
    review_id = review_id.strip().upper()
    if review_id not in reviews:
        raise ApiError(404, "NOT_FOUND", f"No review found with ID {review_id}.")
    snapshot = graph.get_state(reviews[review_id])
    if snapshot.next and snapshot.next != PAUSED:   # a step failed earlier (e.g. AI API down)
        await graph.ainvoke(None, reviews[review_id])   # finish it, so it pauses for review again
        raise ApiError(409, "INVALID_TRANSITION", f"Review {review_id} was updated after an "
                       "error. Read it again before deciding.")
    if snapshot.next != PAUSED:
        raise ApiError(409, "INVALID_TRANSITION", f"Review {review_id} is not waiting for a decision.")
    if snapshot.values["actor"]["actor_id"] == actor.actor_id:
        raise ApiError(403, "FORBIDDEN_ROLE", "You cannot review your own investigation.")
    await graph.ainvoke(Command(resume={
        "decision": decision, "rationale": rationale, "decided_by": actor.actor_id,
        "decided_at": datetime.now(timezone.utc).isoformat()}), reviews[review_id])
    return _view(review_id)
