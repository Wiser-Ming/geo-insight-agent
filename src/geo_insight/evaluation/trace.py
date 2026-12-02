def assess_trace(events: list[dict], allowed: tuple[str, ...], max_calls: int) -> dict:
    issues = set()
    completed = set()
    calls = invalid = failures = 0
    reason = None
    if [event["seq"] for event in events] != list(range(1, len(events) + 1)):
        issues.add("sequence")
    for event in events:
        kind = event["kind"]
        if kind == "task" and not set(event.get("depends_on", ())) <= completed:
            issues.add("dependency")
        if kind == "verified" and event.get("supported"):
            completed.add(event["id"])
        if kind == "tool":
            calls += 1
            if event["tool"] not in allowed:
                issues.add("permission")
            if event["tool"] not in allowed or event.get("result") in {"blocked", "invalid_args", "duplicate"}:
                invalid += 1
            failures += event.get("result") in {"network_error", "timeout", "source_unavailable"}
        if kind == "replan" and not event.get("trigger"):
            issues.add("unjustified_replan")
        if kind == "stop":
            reason = event.get("reason")
    if calls > max_calls:
        issues.add("call_budget")
    if not reason or not events or events[-1]["kind"] != "stop":
        issues.add("missing_stop")
    if reason == "fixture_error":
        issues.add("unassessable_failure")
    return {"issues": sorted(issues), "calls": calls, "invalid_calls": invalid, "source_failures": failures,
            "stop_reason": reason}
