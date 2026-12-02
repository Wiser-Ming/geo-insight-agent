from collections import defaultdict
from dataclasses import asdict, dataclass
from hashlib import sha256
from itertools import combinations
import json
import re
from urllib.parse import urlsplit, urlunsplit

from geo_insight.analytics.entities import firm_key, normalized_name
from geo_insight.analytics.extraction import ExtractionService
from geo_insight.analytics.metrics import MetricService, _rate, _url_key
from geo_insight.casework.acceptance import jaccard
from geo_insight.casework.questions import QuestionService
from geo_insight.core.access import Actor, Ref
from geo_insight.core.store import Store
from geo_insight.evidence.store import EvidenceStore
from geo_insight.observations.imports import ObservationService
from geo_insight.security.redaction import PRIVATE_CHAT, public_reference_url


@dataclass(frozen=True)
class BrandScope:
    name: str
    aliases: tuple[str, ...] = ()
    website: str | None = None
    reference_pages: tuple[str, ...] = ()
    site_evidence: tuple[Ref, ...] = ()


def redact_observation_text(value: str, limit: int | None = None) -> str:
    value = PRIVATE_CHAT.sub("[私有会话已隐藏]", value)
    return re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[号码已隐藏]", value)[:limit]


def _page(value) -> tuple[str, str] | None:
    if not isinstance(value, str) or PRIVATE_CHAT.search(value):
        return None
    key = _url_key(value)
    if key is None:
        return None
    url = urlsplit(key[0])
    return sha256(key[0].encode()).hexdigest(), urlunsplit((url.scheme, url.netloc, url.path, "", ""))


def _recommendations(row):
    if row["group"] != "recommendation" or row["extraction_state"] != "approved" or row["extraction_coverage"] != "complete":
        return None
    return {item["entity_key"] for item in row["entities"] if item["stance"] == "recommended" and item["entity_key"]}


def _sources(row, field, checked):
    if row["observation_id"] not in checked or any(not item["page_id"] for item in row[field]):
        return None
    return {item["page_id"] for item in row[field]}


def _visible_panel(entries):
    panel = []
    for item in entries:
        entry = item if isinstance(item, dict) else {"url": item}
        page_id, url = _page(entry.get("url")) or (None, None)
        panel.append({"ordinal": entry.get("ordinal"), "page_id": page_id, "url": url,
                      "title": redact_observation_text(str(entry.get("title") or entry.get("title_as_visible") or ""), 250)})
    return panel


def _observed_coverage(rows, field, checked, domain=None):
    members = {row["observation_id"] for row in rows}
    reviewed = checked & members
    present, unlocated = set(), set()
    for row in rows:
        member = row["observation_id"]
        if member not in reviewed:
            continue
        for item in row[field]:
            host = urlsplit(item["url"]).hostname if item["url"] else None
            if host is None:
                unlocated.add(member)
            elif domain is None or _same_domain(host, domain):
                present.add(member)
    return {"observed_members": tuple(sorted(present)), "checked_members": tuple(sorted(reviewed)),
            "unchecked_members": tuple(sorted(members - reviewed)), "unlocated_members": tuple(sorted(unlocated)),
            "share_of_checked": len(present) / len(reviewed) if reviewed else None}


def _coverage(rows, panel_checked, inline_checked, domain=None):
    return {"panel": _observed_coverage(rows, "panel", panel_checked, domain),
            "inline": _observed_coverage(rows, "inline", inline_checked, domain)}


def _same_domain(host, domain):
    return host == domain or host.endswith("." + domain)


def _site_evidence(store, actor, scope, domain):
    if not scope.site_evidence:
        return []
    if not domain:
        raise ValueError("Website evidence needs an explicitly declared official domain")
    evidence = EvidenceStore(store)
    captures = []
    with store.connection() as con:
        for ref in scope.site_evidence:
            evidence.read_raw(actor, ref)
            rows = con.execute("""SELECT requested_url, final_url FROM public_source_reads
                                  WHERE project_id=? AND raw_digest=? ORDER BY requested_url""",
                               (actor.project_id, ref.object_id)).fetchall()
            in_scope = []
            for row in rows:
                requested, final = _page(row["requested_url"]), _page(row["final_url"])
                if requested and final and all(_same_domain(urlsplit(url).hostname, domain) for _, url in (requested, final)):
                    in_scope.append({"ref": asdict(ref), "requested_url": requested[1], "final_url": final[1]})
            if not in_scope:
                raise ValueError("Website evidence lacks a registered public read within the declared brand domain")
            captures.extend(in_scope)
    return captures


def _brand_scopes(scopes):
    known = {}
    aliases = {}
    for scope in scopes:
        key = firm_key(scope.name)
        if not scope.name.strip() or key in known:
            raise ValueError("Brand scopes require unique non-empty names")
        for alias in (scope.name, *scope.aliases):
            normalized = normalized_name(alias)
            if not normalized or (normalized in aliases and aliases[normalized] != key):
                raise ValueError("A brand alias must belong to a single named scope")
            aliases[normalized] = key
        if any(_page(url) is None for url in (*scope.reference_pages, *((scope.website,) if scope.website else ()))):
            raise ValueError("Brand scope links must be valid public HTTP URLs")
        known[key] = scope
    return known, aliases


def _reviewed(row):
    return row["extraction_state"] == "approved" and row["extraction_coverage"] == "complete"


def _brand_counts(rows, selected):
    approved_mention, approved_recommendation, candidate_mention, candidate_recommendation, unknown = (
        set(), set(), set(), set(), set()
    )
    for row in rows:
        key = row["observation_id"]
        matches = selected.get(key, ())
        recommended = any(item["stance"] == "recommended" for item in matches)
        if _reviewed(row):
            if matches:
                approved_mention.add(key)
            if recommended:
                approved_recommendation.add(key)
        else:
            unknown.add(key)
            if matches:
                candidate_mention.add(key)
            if recommended:
                candidate_recommendation.add(key)
    members = tuple(row["observation_id"] for row in rows)
    return {"mention": asdict(_rate(approved_mention, members, unknown)),
            "recommendation": asdict(_rate(approved_recommendation, members, unknown)),
            "candidate_mention_members": tuple(sorted(candidate_mention)),
            "candidate_recommendation_members": tuple(sorted(candidate_recommendation))}


def _analyze_brands(store, actor, rows, scopes, panel_checked, inline_checked):
    known, aliases = _brand_scopes(scopes)
    populations = defaultdict(list)
    intents = defaultdict(list)
    knowledge_intents = defaultdict(list)
    matched = defaultdict(lambda: defaultdict(list))
    knowledge_matched = defaultdict(lambda: defaultdict(list))
    names = {key: scope.name for key, scope in known.items()}
    scope_names = {normalized_name(scope.name): key for key, scope in known.items()}
    for row in rows:
        populations[row["group"]].append(row)
        if row["group"] not in {"recommendation", "knowledge"}:
            continue
        if row["group"] == "recommendation":
            intents[row["intent"]].append(row)
        else:
            knowledge_intents[row["intent"]].append(row)
        if row["extraction_state"] not in {"approved", "pending_review"}:
            continue
        for match in row["entities"]:
            if not match["anchor_matches_original"]:
                continue
            normalized = normalized_name(match["name"])
            key = aliases.get(normalized) or scope_names.get(normalized) or match["entity_key"]
            if not key:
                continue
            names.setdefault(key, match["name"])
            if row["group"] == "knowledge":
                knowledge_matched[key][row["observation_id"]].append(match)
            else:
                matched[key][row["observation_id"]].append(match)

    analysis = {}
    for key, name in sorted(names.items()):
        scope = known.get(key)
        selected = matched[key]
        selected_knowledge = knowledge_matched[key]
        evidence, reasons, knowledge_evidence = [], [], []
        for row in populations["recommendation"]:
            for match in selected.get(row["observation_id"], ()):
                record = {"observation_id": row["observation_id"], "intent": row["intent"],
                          "original": row["evidence"], "extraction": row["extraction_ref"],
                          "extraction_state": row["extraction_state"], "entity_name": match["name"],
                          "stance": match["stance"], "start": match["start"], "end": match["end"]}
                evidence.append(record)
                reason = match["reason"]
                if match["stance"] != "recommended" or not reason or not reason["anchor_matches_original"]:
                    continue
                reasons.append({**record, **reason})
        for row in populations["knowledge"]:
            for match in selected_knowledge.get(row["observation_id"], ()):
                knowledge_evidence.append({
                    "observation_id": row["observation_id"], "intent": row["intent"],
                    "original": row["evidence"], "extraction": row["extraction_ref"],
                    "extraction_state": row["extraction_state"], "entity_name": match["name"],
                    "stance": match["stance"], "start": match["start"], "end": match["end"],
                })
        site = _page(scope.website) if scope and scope.website else None
        domain = urlsplit(site[1]).hostname.removeprefix("www.") if site else None
        coverage = {group: _coverage(populations[group], panel_checked, inline_checked, domain)
                    for group in ("recommendation", "knowledge")} if domain else None
        analysis[key] = {"name": name, **_brand_counts(populations["recommendation"], selected),
                         "knowledge": _brand_counts(populations["knowledge"], selected_knowledge),
                         "negative_members": tuple(sorted({item["observation_id"] for item in evidence
                                                           if item["stance"] == "negated"})),
                         "knowledge_negative_members": tuple(sorted({item["observation_id"] for item in knowledge_evidence
                                                                     if item["stance"] == "negated"})),
                         "identity_basis": "declared_alias_scope" if scope else "recorded_entity_key",
                         "aliases": scope.aliases if scope else (),
                         "by_intent": {intent: _brand_counts(items, selected) for intent, items in sorted(intents.items())},
                         "knowledge_by_intent": {intent: _brand_counts(items, selected_knowledge)
                                                 for intent, items in sorted(knowledge_intents.items())},
                         "mentions_evidence": evidence, "knowledge_evidence": knowledge_evidence,
                         "reasons": reasons,
                         "official_domain": domain, "official_coverage": coverage,
                         "site_evidence": _site_evidence(store, actor, scope, domain) if scope else [],
                         "site_reference_pages": tuple(public_reference_url(page) for page in scope.reference_pages)
                         if scope else ()}
    return analysis


def _stability_summary(pairs):
    summary = {}
    for field in ("recommendation", "panel", "inline"):
        applicable = [item[field] for item in pairs if field != "recommendation" or item["group"] == "recommendation"]
        measurements = [item["value"] for item in applicable if item["value"] is not None]
        summary[field] = {"measured_pairs": len(measurements),
                          "unknown_pairs": sum(item["state"] == "unknown" for item in applicable),
                          "empty_pairs": sum(item["state"] == "empty_union" for item in applicable),
                          "not_applicable_pairs": len(pairs) - len(applicable),
                          "mean_jaccard": sum(measurements) / len(measurements) if measurements else None}
    return summary


def _competitor_report(brand_analysis: dict, brand_scopes: tuple[BrandScope, ...]) -> dict:
    known, aliases = _brand_scopes(brand_scopes)
    target_names = {normalized_name(scope.name) for scope in brand_scopes}
    target_names.update(scope_name for scope_name, key in aliases.items() if key in known)
    entries = []
    for key, item in brand_analysis.items():
        if normalized_name(item["name"]) in target_names:
            continue
        recommendation = item["recommendation"]
        mention = item["mention"]
        knowledge = item.get("knowledge") or {}
        approved_recommended = set(recommendation["numerator_members"])
        pending_recommended = set(item["candidate_recommendation_members"])
        approved_mention = set(mention["numerator_members"])
        pending_mention = set(item["candidate_mention_members"])
        recommended = sorted(approved_recommended | pending_recommended)
        mentions = sorted(approved_mention | pending_mention)
        knowledge_members = sorted(set((knowledge.get("mention") or {}).get("numerator_members", ()))
                                   | set((knowledge.get("recommendation") or {}).get("numerator_members", ()))
                                   | set(knowledge.get("candidate_mention_members", ()))
                                   | set(knowledge.get("candidate_recommendation_members", ())))
        ordinary = {row["observation_id"] for row in item["mentions_evidence"] if row["stance"] == "mention"}
        negative = list(item["negative_members"])
        knowledge_negative = list(item["knowledge_negative_members"])
        if not recommended and not mentions and not knowledge_members and not negative:
            continue
        if recommended and approved_recommended and pending_recommended:
            evidence_state, basis = "mixed", "approved and pending recommendation evidence are both retained"
        elif recommended and approved_recommended:
            evidence_state, basis = "approved", "approved recommendation evidence"
        elif recommended:
            evidence_state, basis = "pending_review", "pending recommendation candidate from this run"
        elif knowledge_members and ordinary:
            evidence_state, basis = ("mention_and_knowledge",
                                     "ordinary mention in recommendation questions and knowledge-type evidence are both retained")
        elif knowledge_members and negative:
            evidence_state, basis = ("negated_and_knowledge",
                                     "negative recommendation evidence and knowledge-type evidence are both retained")
        elif knowledge_members:
            evidence_state, basis = "knowledge_only", "brand appears only in knowledge-type evidence"
        elif negative and ordinary:
            evidence_state, basis = "mention_and_negated", "ordinary and negative mentions are both retained"
        elif negative:
            evidence_state, basis = "negated_only", "only negative mentions were observed"
        else:
            evidence_state, basis = "mention_only", "only ordinary mentions were observed"
        entries.append({
            "entity_key": key, "name": item["name"],
            "approved_recommended_members": sorted(approved_recommended),
            "pending_recommended_members": sorted(pending_recommended),
            "approved_mention_members": sorted(approved_mention),
            "pending_mention_members": sorted(pending_mention),
            "recommended_members": recommended, "mention_members": mentions,
            "knowledge_members": knowledge_members,
            "negative_members": negative, "knowledge_negative_members": knowledge_negative,
            "evidence_state": evidence_state,
            "basis": basis,
        })
    entries.sort(key=lambda item: (-len(item["recommended_members"]), -len(item["mention_members"]),
                                   -len(item["knowledge_members"]), item["name"]))
    selected = entries[:3]
    if len(selected) >= 2:
        state = "available"
        reason = "Competitors are ranked by this run's recommendation members, then mention members."
    else:
        state = "insufficient"
        reason = ("This run has fewer than two observed brand candidates; "
                  "only the actual candidates are shown.")
    return {"state": state, "reason": reason, "selected": selected, "candidates": entries}


def comparison_report(store: Store, actor: Actor, snapshot: Ref, *, brand_scopes: tuple[BrandScope, ...] = ()) -> dict:
    metrics = MetricService(store).read_snapshot(actor, snapshot)
    questions = QuestionService(store).read(actor, Ref(**metrics["scope"]["question_set"]))
    by_id = {question.question_id: question for question in questions.questions}
    observations = ObservationService(store)
    extraction = ExtractionService(store)
    with store.connection() as con:
        versions = {(row["parent_kind"], row["parent_id"]): row["parent_revision"] for row in con.execute(
            """SELECT parent_kind,parent_id,parent_revision FROM lineage_edges
               WHERE project_id=? AND child_kind='metrics' AND child_id=? AND child_revision=?""",
            (actor.project_id, snapshot.object_id, snapshot.revision),
        )}
    panel_checked = set(metrics["panel_checked_members"])
    inline_checked = set(metrics["inline_checked_members"])
    by_question = defaultdict(list)
    by_intent = defaultdict(list)
    rows = []
    for key in [*metrics["denominator_members"], *metrics["knowledge_members"]]:
        ref = Ref(actor.project_id, "observation", key, 1)
        capture = observations.read(actor, ref)
        question = by_id[capture.question_id]
        raw = json.loads(observations.evidence.read_raw(actor, capture.original))
        revision = versions.get(("extraction", key))
        review = extraction.read(actor, Ref(actor.project_id, "extraction", key, revision)) if revision else None
        citations = observations.effective_reference_view(actor, ref, versions.get(("reference_bundle", key), 0))
        panel = _visible_panel(citations.panel)
        by_ordinal = {item["ordinal"]: (item["page_id"], item["url"]) for item in panel if item["ordinal"] is not None}
        inline = []
        for marker in citations.inline:
            if not isinstance(marker, dict):
                continue
            ordinal = marker.get("panel_ordinal")
            page_id, url = _page(marker.get("url")) or by_ordinal.get(ordinal, (None, None))
            anchor = {"page_id": page_id, "url": url, "panel_ordinal": ordinal,
                      "start": marker.get("start"), "end": marker.get("end")}
            if citations.inline_state is not None:
                anchor["text"] = redact_observation_text(marker.get("text") or "", 200)
            inline.append(anchor)
        matches = []
        reason_citations = reason_panel = None
        if review and review.reason_reference_revision is not None:
            if citations.revision == review.reason_reference_revision:
                reason_citations, reason_panel = citations, panel
            else:
                reason_citations = observations.effective_reference_view(actor, ref, review.reason_reference_revision)
                reason_panel = _visible_panel(reason_citations.panel)
        for match in review.entity_matches if review else ():
            reason = match.reason_claim
            reason_pages = [page for page in reason_panel or ()
                            if reason and page["ordinal"] in reason.reference_ordinals and page["page_id"]]
            matches.append({"name": redact_observation_text(match.name, 200), "entity_key": match.entity_key, "stance": match.stance,
                            "kind": match.kind,
                            "rank": match.rank, "start": match.start, "end": match.end,
                            "anchor_matches_original": capture.answer[match.start:match.end] == match.quote,
                            "reason": {"excerpt": redact_observation_text(reason.text, 300), "start": reason.start, "end": reason.end,
                                       "references": reason.reference_ordinals, "state": reason.fact_state,
                                       "reference_pages": reason_pages,
                                       "reference_evidence": asdict(reason_citations.original) if reason_pages and reason_citations.original else None,
                                       "anchor_matches_original": capture.answer[reason.start:reason.end] == reason.text} if reason else None})
        item = {"observation_id": key, "question_id": question.question_id, "prompt": redact_observation_text(question.prompt, 500),
                "group": question.kind, "intent": question.intent, "source_type": capture.source_type,
                "capture_method": raw.get("collection_method"), "captured_at": capture.captured_at,
                "answer_excerpt": redact_observation_text(capture.answer, 260), "entities": matches,
                "extraction_state": review.state if review else "unreviewed",
                "extraction_coverage": review.coverage if review else "unknown",
                "extraction_ref": asdict(review.ref) if review else None,
                "reference_state": citations.state, "reference_revision": citations.revision,
                "panel": panel, "inline": inline,
                "evidence": asdict(capture.original), "reference_evidence": asdict(citations.original) if citations.original else None}
        if citations.panel_state is not None or citations.inline_state is not None:
            item.update(panel_state=citations.panel_state, inline_state=citations.inline_state)
        by_question[question.question_id].append(item)
        by_intent[(question.kind, question.intent)].append(key)
        rows.append(item)
    similarity = [{
        "question_id": key, "group": left["group"], "members": [left["observation_id"], right["observation_id"]],
        "recommendation": asdict(jaccard(_recommendations(left), _recommendations(right))),
        "panel": asdict(jaccard(_sources(left, "panel", panel_checked), _sources(right, "panel", panel_checked))),
        "inline": asdict(jaccard(_sources(left, "inline", inline_checked), _sources(right, "inline", inline_checked))),
    } for key, items in sorted(by_question.items()) for left, right in combinations(items, 2)]
    pages = {}
    for raw_url, rates in metrics["pages"].items():
        if page := _page(raw_url):
            page_id, url = page
            pages[page_id] = {"url": url, **rates}
    brand_analysis = _analyze_brands(store, actor, rows, brand_scopes, panel_checked, inline_checked)
    return {"snapshot": asdict(snapshot), "record_count": len(rows), "scope": metrics["scope"], "observations": rows,
            "entities": metrics["entities"], "pages": pages, "domains": metrics["domains"], "similarity": similarity,
            "brand_analysis": brand_analysis,
            "competitors": _competitor_report(brand_analysis, brand_scopes),
            "stability_summary": _stability_summary(similarity),
            "source_groups": [{"group": group, "intent": intent,
                               **_coverage([row for row in rows if row["observation_id"] in members], panel_checked, inline_checked)}
                              for (group, intent), members in sorted(by_intent.items())],
            "intent_groups": [{"group": group, "intent": intent, "members": members}
                              for (group, intent), members in sorted(by_intent.items())]}
