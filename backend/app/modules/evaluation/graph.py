import operator
from time import monotonic
from app.modules.operations.telemetry import engine_context, record, task, trace
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.modules.evaluation.matcher import EvidenceMatcher
from app.modules.evaluation.rules import evaluate_candidate, score_candidates


class EvaluationState(TypedDict):
    snapshot: dict
    candidates: Annotated[list[dict], operator.add]
    result: dict


class CandidateInput(TypedDict):
    constraints: dict | None
    items: list[dict]
    candidate: dict
    model: dict | None


def fan_out(state: EvaluationState):
    snapshot = state["snapshot"]
    return [
        Send("match_and_check", {"items": snapshot["items"], "candidate": candidate, "model": snapshot["model"],
                                 "constraints": snapshot.get("constraints")})
        for candidate in snapshot["candidates"]
    ]


def build_graph(matcher: EvidenceMatcher, *, checkpointer=None):
    def match_and_check(state: CandidateInput):
        candidate = state["candidate"]
        matching = candidate.get("cached_matching")
        if matching is None:
            matching = matcher.suggest(state["model"], state["items"], candidate["evidence"])
        return {"candidates": [evaluate_candidate(state["items"], candidate, matching, state.get("constraints"))]}

    def score(state: EvaluationState):
        started = monotonic()
        result = score_candidates(state["snapshot"], state["candidates"])
        engine = engine_context.get()
        if engine is not None:
            record(engine, "graph.score", started, "COMPLETED", task_id=task.get(), correlation=trace.get())
        return {"result": result}

    builder = StateGraph(EvaluationState)
    builder.add_node("match_and_check", match_and_check)
    builder.add_node("score", score)
    builder.add_conditional_edges(START, fan_out, ["match_and_check"])
    builder.add_edge("match_and_check", "score")
    builder.add_edge("score", END)
    return builder.compile(checkpointer=checkpointer)
