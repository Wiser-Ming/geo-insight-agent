from collections import defaultdict
from hashlib import sha256
from urllib.parse import urlsplit

from geo_insight.agent.live import public_model_text
from geo_insight.agent.public_sources import _VisibleText
from geo_insight.analytics.metrics import MetricService, _url_key
from geo_insight.core.access import Ref
from geo_insight.evidence.store import EvidenceStore
from geo_insight.security.redaction import public_reference_url


def _capture_index(store, actor, pages):
    evidence = EvidenceStore(store)
    verified = defaultdict(dict)
    for page in pages:
        ref = Ref(**page["evidence"])
        if ref.project_id != actor.project_id:
            continue
        # Only attach bytes actually registered for this page, not an unrelated raw object.
        with store.connection() as con:
            registered = con.execute(
                """SELECT media_type FROM public_source_reads WHERE project_id=? AND raw_digest=?
                   AND requested_url=? AND final_url=?""",
                (actor.project_id, ref.object_id, page["url"], page["final_url"]),
            ).fetchone()
        if not registered or not registered["media_type"].startswith("text/"):
            continue
        try:
            original = evidence.read_raw(actor, ref)
        except (OSError, ValueError):
            continue
        parser = _VisibleText()
        parser.feed(original.decode("utf-8", errors="replace"))
        parts = [part for part in parser.parts if len(part) >= 8]
        candidate = page.get("anchor")
        anchor = candidate if candidate in parts else next(iter(parts), "")
        if not anchor:
            continue
        item = {"evidence_ref": page["evidence"], "anchor": public_model_text(anchor)[:280],
                "role": page["role"]}
        for url in (page["url"], page["final_url"]):
            if public_reference_url(url) and (key := _url_key(url)):
                verified[sha256(key[0].encode()).hexdigest()][ref.object_id] = item
    return verified


def _surface(rows, field, checked):
    members = {row["observation_id"] for row in rows}
    eligible = members & checked
    pages, domains, evidence = defaultdict(set), defaultdict(set), {}
    for row in rows:
        member = row["observation_id"]
        if member not in eligible:
            continue
        for item in row[field]:
            url = public_reference_url(item.get("url") or "")
            if not url or not item.get("page_id"):
                continue
            identity = item["page_id"]
            pages[identity].add(member)
            domains[urlsplit(url).hostname].add(member)
            evidence.setdefault(identity, {"public_url": url, "title": public_model_text(item.get("title") or "")})
    ordered = sorted(pages, key=lambda key: (-len(pages[key]), evidence[key]["public_url"], key))
    return {
        "denominator_members": sorted(eligible), "unchecked_members": sorted(members - eligible),
        "sources": [{"page_key": key, **evidence[key], "numerator_members": sorted(pages[key])}
                    for key in ordered],
        "domains": [{"domain": host, "numerator_members": sorted(ids)} for host, ids in
                    sorted(domains.items(), key=lambda item: (-len(item[1]), item[0]))],
    }


def build_business_findings(store, actor, snapshot, comparison, capture_pages) -> dict:
    metric = MetricService(store).read_snapshot(actor, snapshot)
    members = set(metric["denominator_members"]) | set(metric["knowledge_members"])
    observations = comparison["observations"]
    if len(observations) != len(members) or {row["observation_id"] for row in observations} != members:
        raise ValueError("Business findings require the exact observation set")
    archived = _capture_index(store, actor, capture_pages)
    question_rows = defaultdict(list)
    type_rows = defaultdict(list)
    for row in observations:
        type_rows[row["group"]].append(row)
        question_rows[row["question_id"]].append(row)
    checked = {side: set(metric[f"{side}_checked_members"]) for side in ("panel", "inline")}

    groups, findings, sources = [], [], {}
    for key, rows in [*sorted(type_rows.items()), *sorted(question_rows.items())]:
        first = rows[0]
        per_question = key in question_rows
        label = first["intent"] if per_question else {"recommendation": "推荐意图", "knowledge": "知识咨询"}[key]
        group = {"key": key, "label": label, "question_id": key if per_question else None,
                 "prompt": first["prompt"] if per_question else None, "kind": first["group"],
                 "members": sorted(row["observation_id"] for row in rows)}
        for side, title in (("panel", "参考面板"), ("inline", "答内引用")):
            surface = _surface(rows, side, checked[side])
            group[side] = surface
            n = len(surface["denominator_members"])
            waiting = len(surface["unchecked_members"])
            leaders = surface["domains"][:2]
            leading_names = [f"{entry['domain']} 出现在 {len(entry['numerator_members'])}/{n} 条"
                             for entry in leaders]
            statement = (f"{label}的{title}可核对 {n}/{len(rows)} 条"
                         + ("，" + "，".join(leading_names) if leading_names else "") + "。")
            findings.append({
                "key": f"{key}-{side}", "question_group": key, "statement": statement,
                "state": "observed" if n else "needs_review",
                "evidence": surface["denominator_members"] if n else group["members"],
                "metric": {"kind": side, "denominator_members": surface["denominator_members"],
                           "unchecked_members": surface["unchecked_members"], "domains": leaders,
                           "sources": surface["sources"][:3]},
                "limitations": [f"另有 {waiting} 条状态未知。"] if waiting else [],
            })
            for entry in surface["sources"]:
                identity = entry["page_key"]
                records = list(archived.get(identity, {}).values())
                has_conflict = len({record["anchor"] for record in records}) > 1
                state = "conflicting_versions" if has_conflict else "archived" if records else "reference_seen"
                source = sources.setdefault(identity, {
                    "page_key": identity, "public_url": entry["public_url"], "title": entry["title"],
                    "observations": set(), "surfaces": set(), "role": "observed_source",
                    "verification_state": state,
                    **(records[0] if records and not has_conflict else {}),
                })
                source["observations"].update(entry["numerator_members"])
                source["surfaces"].add(side)
        groups.append(group)

    ordered_sources = sorted(sources.values(), key=lambda item: (-len(item["observations"]), item["public_url"], item["page_key"]))
    for source in ordered_sources:
        source["observations"] = sorted(source["observations"])
        source["surfaces"] = sorted(source["surfaces"])
        if source["verification_state"] == "archived":
            findings.append({"key": "source-" + source["page_key"][:16], "question_group": None,
                             "statement": f"已归档的来源原文记载「{source['anchor']}」。",
                             "state": "archived_quote", "source_page_key": source["page_key"],
                             "evidence": source["observations"], "limitations": ["此摘录仅支持该原文表述。"]})
    proof_versions = {row["observation_id"]: row.get("reference_revision", 0) or 0 for row in observations}
    originals = {row["evidence"]["object_id"]: row["observation_id"] for row in observations}
    return {"groups": groups, "findings": findings, "sources": ordered_sources, "included": len(members),
            "reference_revisions": proof_versions, "original_observations": originals}
