from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.release import check_release
from test_imports import project


def test_release_distinguishes_partial_business_and_unverified_engineering(project):
    store, actor, frozen = project
    metric = MetricService(store).compute_metrics(actor, MetricQuery(frozen, "exploratory", "快速"))
    result = check_release(store, actor, metric.ref)
    assert result["core_business"]["status"] == "incomplete"
    assert result["core_business"]["checks"]["formal_sampling"] == "incomplete"
    assert result["full_agent"]["status"] == "pending_external_acceptance"
