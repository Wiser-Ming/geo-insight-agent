from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.delivery.export import ExportOptions, ExportService


def check_release(store: Store, actor: Actor, snapshot: Ref) -> dict:
    report = ExportService(store).export_case(actor, snapshot, ExportOptions()).payload
    rec = report["metrics"]["recommendation"]["n"]
    knowledge = report["metrics"]["knowledge"]["n"]
    artifact_states = {item["ref"]["object_id"]: item["state"] for item in
                       sorted(report["artifacts"], key=lambda item: item["ref"]["revision"])}
    core = {
        "formal_sampling": ("passed" if report["cohort"] == "formal" and rec == 6 and knowledge == 4 else "incomplete"),
        "full_entity_annotation": "pending_review" if report["unresolved_recommendation_annotations"] else "recorded",
        "diagnosis_evidence_graph": "recorded" if any(item["child"]["kind"] == "diagnosis"
                                                       for item in report["flows"]["dependents"]) else "missing",
        "draft_artifacts": "present" if len(artifact_states) >= 2 else "incomplete",
        "strategy_screening": "recorded" if report["strategies"] else "missing",
        "commercial_feasibility": "pending" if not report["strategies"] or any(
            item["gate"] != "execution_ready" for item in report["strategies"]) else "requires_independent_release_confirmation",
        "lawyer_review": report["release_status"],
    }
    core_status = "research_demo_candidate" if all(core[key] == expected for key, expected in {
        "formal_sampling": "passed", "diagnosis_evidence_graph": "recorded", "draft_artifacts": "present",
        "strategy_screening": "recorded"}.items()) else "incomplete"
    return {"snapshot": report["snapshot"], "disclaimer": report["case_disclaimer"],
            "core_business": {"status": core_status, "checks": core},
            "full_agent": {"status": "pending_external_acceptance", "checks": {
                "live_provider": "verify_against_provider_receipt", "live_comparisons": "require_g4_and_authorized_run_receipts",
                "external_search": "verify_against_search_receipt"}},
            "sample_counts": {"recommendation": rec, "knowledge": knowledge}}
