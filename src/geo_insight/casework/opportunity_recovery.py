"""Re-interpret this run's archived pages after a parser repair, without new external calls."""
from dataclasses import asdict
import json

from geo_insight.agent.events import append_event
from geo_insight.analytics.comparison import comparison_report
from geo_insight.collection.scheduler import CollectionService
from geo_insight.core.access import Ref
from geo_insight.casework.opportunity import select_opportunity
from geo_insight.delivery.report_revisions import DeliveryRevisionService


def recheck_recorded_sources(store, actor, run, *, intent, topic, recorded_queries=None):
    service = CollectionService(store)
    detail = service.status(actor, run)
    if detail['state'] != 'complete' or detail['mode'] != 'browser_live':
        raise ValueError('Source reinterpretation requires a completed consumer run')
    prior = detail['research'] or {}
    snapshot = service.runs.research_snapshot(actor, run)
    if not snapshot or prior.get('snapshot') != asdict(snapshot):
        raise ValueError('Source reinterpretation requires the frozen current snapshot')
    selection = prior.get('target_selection') or {}
    pinned = set((prior.get('source_recheck') or {}).get('archive_evidence_ids', []))
    captures = [event for event in selection.get('research', {}).get('events', [])
                if event.get('state') == 'captured' or event.get('state') == 'archive'
                and event.get('ref', {}).get('object_id') in pinned]
    digests = frozenset(event['ref']['object_id'] for event in captures if event.get('ref', {}).get('project_id') == actor.project_id)
    allowed_urls = {event['url'] for event in captures}
    if not digests:
        raise ValueError('No page capture from this run is available to reinterpret')
    if recorded_queries is None:
        with store.connection() as con:
            rows = con.execute('SELECT payload FROM research_tool_results WHERE project_id=? AND run_id=?',
                               (actor.project_id, run.object_id)).fetchall()
        recorded_queries = {}
        for row in rows:
            result = json.loads(row['payload'])
            data = result.get('data') or {}
            if result.get('status') == 'ok' and data.get('provider') == 'deepseek_search':
                recorded_queries[data['query']] = tuple(data.get('urls') or ())
    def cached_search(query):
        return tuple(url for url in recorded_queries.get(query, ()) if url in allowed_urls)
    terms = tuple(dict.fromkeys([intent.get('service', ''), *intent.get('service_terms', [])]))
    terms = tuple(term for term in terms if term)
    fresh = select_opportunity(store, actor, run, snapshot, comparison_report(store, actor, snapshot),
        topic=topic, region=intent.get('region', ''), service_terms=terms,
        specified_brand=intent.get('target_brand'), search=cached_search, archive_evidence_ids=digests,
        research_round=selection.get('research_round', 0))
    fresh['research']['mode'] = 'same_run_recorded_sources'
    fresh['research']['search_status'] = 'same_run_search_receipts'
    updated = {**prior, 'target_selection': fresh, 'stop_reason': fresh['stop_reason'],
               'source_recheck': {'kind': 'visible-footer-v2', 'previous_stop_reason': prior.get('stop_reason'),
                                  'archive_evidence_ids': sorted(digests)}}
    with store.transaction() as con:
        DeliveryRevisionService(store).freeze_current(actor, run, con=con)
        con.execute('UPDATE collection_research SET result=? WHERE project_id=? AND run_id=? AND metric_id=?',
                    (json.dumps(updated, ensure_ascii=False), actor.project_id, run.object_id, snapshot.object_id))
        append_event(con, run, 'geo_target_selection', {'state': fresh['stop_reason'],
            'target': (fresh.get('selected_candidate') or {}).get('name'), 'candidate_count': len(fresh['candidates'])})
    return updated
