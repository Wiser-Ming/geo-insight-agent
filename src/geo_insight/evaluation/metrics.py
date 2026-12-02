from math import ceil

from geo_insight.evaluation.trace import assess_trace


def ratio(numerator: int, denominator: int) -> dict:
    return {"numerator": numerator, "denominator": denominator,
            "value": numerator / denominator if denominator else None}


def _set_scores(rows: list[dict], field: str) -> dict:
    labeled = [row for row in rows if row.get("expected_" + field) is not None and row.get(field) is not None]
    hits = actual = expected = 0
    for row in labeled:
        predicted, gold = set(row[field]), set(row["expected_" + field])
        hits += len(predicted & gold)
        actual += len(predicted)
        expected += len(gold)
    return {"precision": ratio(hits, actual), "recall": ratio(hits, expected),
            "f1": ratio(2 * hits, actual + expected), "coverage": ratio(len(labeled), len(rows))}


def evaluate(dataset: str, rows: list[dict], tools: tuple[str, ...], tool_budget: int) -> dict:
    identifiers = [row["run_id"] for row in rows]
    if dataset not in {"fixture", "real"} or any(row["dataset"] != dataset for row in rows):
        raise ValueError("Separate fixture and real dataset evidence before scoring")
    if len(set(identifiers)) != len(rows):
        raise ValueError("Duplicate evaluation run identity")
    claims = [state for row in rows for state in row.get("claims", {}).values()]
    traces = [assess_trace(row["trace"], tools, tool_budget) for row in rows]
    rankings = [row for row in rows if row.get("expected_rank") is not None]
    recoveries = [row for row in rows if row.get("recovery_expected") is True]
    latency = sorted(row["latency_ms"] for row in rows if row.get("latency_ms") is not None)

    def usage(field):
        known = [row[field] for row in rows if row.get(field) is not None]
        return {"known_total": sum(known) if known else None, "known": len(known), "unknown": len(rows) - len(known)}

    return {"dataset": dataset, "run_ids": identifiers, "entities": _set_scores(rows, "entities"),
            "recommendations": _set_scores(rows, "recommendations"),
            "ranking_exact": ratio(sum(row.get("rank") == row["expected_rank"] for row in rankings), len(rankings)),
            "evidence_support": ratio(claims.count("supported"), len(claims)), "unknown_claims": claims.count("unknown"),
            "task_success": ratio(sum(row.get("status") == "completed" for row in rows), len(rows)),
            "recovery_success": ratio(sum(row.get("recovered") is True for row in recoveries), len(recoveries)),
            "invalid_tool_calls": ratio(sum(trace["invalid_calls"] for trace in traces), sum(trace["calls"] for trace in traces)),
            "failed_source_calls": sum(trace["source_failures"] for trace in traces),
            "valid_trace": ratio(sum(not trace["issues"] for trace in traces), len(traces)),
            "latency_ms": {"median": latency[ceil(len(latency) * .5) - 1] if latency else None,
                           "p95": latency[ceil(len(latency) * .95) - 1] if latency else None,
                           "known": len(latency)}, "tokens": usage("tokens"), "cost_micros": usage("cost_micros")}
