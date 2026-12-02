from dataclasses import asdict
import json

from geo_insight.casework.acceptance import CaseService
from geo_insight.web.geo_runs import collection_routes
from test_imports import project
from test_web_delivery_flow import _seed, NAME, URL


def test_saved_partial_knowledge_report_does_not_restart_automatically(project, monkeypatch):
    store, actor, _ = project
    _, snapshot = _seed(project, delivery=False)
    from geo_insight.core.access import Ref
    run = Ref(actor.project_id, 'run', 'run-1', 1)
    target = CaseService(store).confirm_run_target(actor, run.object_id, NAME, URL)
    payload = {'state': 'partial', 'snapshot': asdict(snapshot), 'report': {
        'target': {'ref': asdict(target)}, 'business_delivery': {'knowledge_workflow': {'status': 'partial'}}}}
    with store.transaction() as con:
        con.execute('UPDATE collection_research SET delivery=? WHERE project_id=? AND run_id=?',
                    (json.dumps(payload), actor.project_id, run.object_id))
    calls = []
    async def resume(*args, **kwargs): calls.append(args)
    monkeypatch.setattr('geo_insight.web.geo_runs.continue_browser_research', resume)
    _, recover = collection_routes(store, lambda: actor, lambda: actor)
    recover(actor)
    recover(actor)
    assert calls == []
