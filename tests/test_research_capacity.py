from dataclasses import replace
import pytest

from geo_insight.agent.budgets import BudgetExceeded, BudgetPolicy, AttemptRequest
from geo_insight.agent.run_store import RunService
from test_imports import project


def test_authorized_capacity_extension_preserves_money_ceiling_and_denied_history(project):
    store, actor, questions = project
    runs = RunService(store)
    original = BudgetPolicy(tokens=10, tools=0, cost_limit_micros=1000000)
    run = runs.create_run(actor, questions, original)
    runs.admit_tasks(actor, run, ('research',))
    request = AttemptRequest('read-one', 'research', 'read', 'tool')
    with pytest.raises(BudgetExceeded): runs.reserve(actor, run, request)
    with pytest.raises(ValueError):
        runs.extend_research_capacity(actor, run, replace(original, tools=10, cost_limit_micros=2000000), 'user-continue')
    runs.extend_research_capacity(actor, run, replace(original, tools=10, tokens=100), 'user-continue-20261202')
    retried = runs.retry_identity(actor, run, request.action_id)
    assert retried != request.action_id
    assert runs.reserve(actor, run, replace(request, action_id=retried))
    assert runs.policy(actor, run).cost_limit_micros == 1000000
    with store.connection() as con:
        assert con.execute('SELECT state FROM run_attempts WHERE run_id=? AND action_id=?',
                           (run.object_id, 'read-one')).fetchone()[0] == 'denied'
        assert con.execute("SELECT COUNT(*) FROM run_events WHERE run_id=? AND kind='research_capacity_authorized'", (run.object_id,)).fetchone()[0] == 1
