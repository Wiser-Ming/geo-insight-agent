import asyncio
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from geo_insight.collection.collectors import ObservationCollector
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Actor, Ref


class CollectionState(TypedDict, total=False):
    run_id: str
    collection_status: str


def build_collection_graph(service: CollectionService, actor: Actor, collector: ObservationCollector):
    graph = StateGraph(CollectionState)

    async def step(state: CollectionState) -> dict:
        run = Ref(actor.project_id, "run", state["run_id"], 1)
        result = await service.advance(actor, run, collector)
        while result == "rate_limited":
            await asyncio.sleep(min(max(service.wait_seconds(actor, run), .05), 1))
            result = await service.advance(actor, run, collector)
        return {"collection_status": result}

    graph.add_node("capture", step)
    graph.add_edge(START, "capture")
    graph.add_conditional_edges("capture", lambda state: state["collection_status"] in {"imported", "retryable"},
                                {True: "capture", False: END})
    return graph.compile()
