from dataclasses import asdict, replace

from geo_insight.analytics.automatic import extract_visible_candidates
from geo_insight.analytics.comparison import comparison_report
from geo_insight.analytics.extraction import (
    ExtractionCandidate, ExtractionReview, ExtractionService, MentionCandidate,
)
from geo_insight.analytics.metrics import MetricQuery, MetricService
from geo_insight.casework.questions import Question, QuestionService, SamplingConditions
from geo_insight.core.access import Actor, Role
from geo_insight.observations.imports import ImportBatch, ImportRecord, ObservationService
from test_imports import make_obs, project, raw


def test_legal_answer_keeps_spans_stances_and_affiliations():
    answer = ("推荐四川青禾测试律师事务所。不推荐某某律师事务所。"
              "张伟律师在四川青禾测试律师事务所执业。1. 甲律师事务所 2. 乙律师事务所 3. 甲律师事务所")
    result = extract_visible_candidates(answer)
    mentions = {(item.name, item.kind, item.stance) for item in result.mentions}
    assert ("四川青禾测试律师事务所", "firm", "recommended") in mentions
    assert ("某某律师事务所", "firm", "negated") in mentions
    assert ("张伟律师", "lawyer", "mention") in mentions
    assert ("甲律师事务所", "firm", "mention") in mentions
    assert ("乙律师事务所", "firm", "mention") in mentions
    assert result.coverage == "partial"
    for item in result.mentions:
        assert answer[item.start:item.start + len(item.quote)] == item.quote
        assert item.reason is None
    lawyer = next(item for item in result.mentions if item.kind == "lawyer")
    assert lawyer.affiliation == "四川青禾测试律师事务所"
    assert not any(item.name == "离婚律师" for item in result.mentions)


def test_non_legal_brands_are_extracted_without_law_firm_assumptions():
    answer = ("办公室可以选飞利浦空气净化器或小米空气净化器，Blueair 也值得考虑。"
              "建议不要选 IQAir。")
    result = extract_visible_candidates(answer)
    by_name = {item.name: item for item in result.mentions}
    assert by_name["飞利浦"].kind == "brand"
    assert by_name["飞利浦"].stance == "recommended"
    assert by_name["小米"].kind == "brand"
    assert by_name["Blueair"].stance == "recommended"
    assert by_name["IQAir"].stance == "negated"
    assert all(answer[item.start:item.start + len(item.quote)] == item.quote for item in result.mentions)


def test_rank_is_kept_only_for_explicit_ranking_language():
    result = extract_visible_candidates("推荐甲律师事务所，排名第1。乙律师事务所只是提及。")
    by_name = {item.name: item for item in result.mentions}
    assert by_name["甲律师事务所"].stance == "recommended"
    assert by_name["甲律师事务所"].rank == 1
    assert by_name["乙律师事务所"].stance == "mention"
    assert by_name["乙律师事务所"].rank is None

    [brand] = extract_visible_candidates("推荐 Blueair TOP1。").mentions
    assert (brand.name, brand.rank) == ("Blueair", 1)
    explicit_answers = (
        ("推荐 Blueair 空气净化器排名第1。", "Blueair"),
        ("推荐飞利浦空气净化器排名第1。", "飞利浦"),
        ("推荐 Blueair（排名第1）。", "Blueair"),
        ("推荐 Blueair (TOP1)。", "Blueair"),
        ("推荐 Blueair 稳居排名第1。", "Blueair"),
        ("推荐 Blueair 位列榜单排名第1。", "Blueair"),
    )
    for answer, name in explicit_answers:
        [ranked] = extract_visible_candidates(answer).mentions
        assert (ranked.name, ranked.rank) == (name, 1), answer

    for answer in ("推荐 Blueair 排名第1、IQAir 排名第2。", "推荐 Blueair 排名第1和 IQAir 排名第2。"):
        assert [(item.name, item.rank) for item in extract_visible_candidates(answer).mentions] == [
            ("Blueair", 1), ("IQAir", 2),
        ]



def test_approved_extraction_is_not_overwritten_by_a_rerun(project):
    store, actor, questions = project
    observation = make_obs("quality-sample", answer="推荐甲律师事务所和乙律师事务所。")
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("quality", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    service = ExtractionService(store)
    candidate = extract_visible_candidates(observation["answer_markdown"])
    draft = service.stage_extraction(actor, imported, candidate)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    approved = service.review_extraction(
        reviewer, draft, ExtractionReview("approve", "checked",
                                          ExtractionCandidate(candidate.mentions, "complete")))
    assert service.read(actor, approved).state == "approved"
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    report = comparison_report(store, actor, snapshot)
    names = {item["name"] for item in report["brand_analysis"].values()}
    assert {"甲律师事务所", "乙律师事务所"} <= names
    for name in ("甲律师事务所", "乙律师事务所"):
        item = next(value for value in report["brand_analysis"].values() if value["name"] == name)
        assert imported.object_id in item["mention"]["denominator_members"]
        assert imported.object_id in item["recommendation"]["numerator_members"]
    assert report["competitors"]["state"] == "available"
    assert {"甲律师事务所", "乙律师事务所"} <= {item["name"] for item in report["competitors"]["selected"]}
    changed = ExtractionCandidate(candidate.mentions, "complete")
    service.stage_extraction(actor, imported, changed)
    assert service.read(actor, approved).state == "approved"


def test_single_candidate_is_explained_as_insufficient(project):
    store, actor, questions = project
    answer = "推荐甲律师事务所。"
    observation = make_obs("single-sample", answer=answer)
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("single", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    candidate = extract_visible_candidates(answer)
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    service.review_extraction(reviewer, draft, ExtractionReview(
        "approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    competitors = comparison_report(store, actor, snapshot)["competitors"]
    assert competitors["state"] == "insufficient"
    assert len(competitors["selected"]) == 1
    assert "fewer than two" in competitors["reason"]


def test_no_brand_answer_stages_no_candidates():
    result = extract_visible_candidates("这类服务需要先核验公开资料、执业范围和收费说明。")
    assert result.mentions == ()


def test_uncertain_or_document_text_is_not_a_recommended_brand():
    result = extract_visible_candidates("是否推荐 Blueair 仍待核实。详见 PDF 和 FAQ 说明。")
    blueair = next(item for item in result.mentions if item.name == "Blueair")
    assert blueair.stance == "mention"
    assert not any(item.name in {"PDF", "FAQ"} for item in result.mentions)


def test_explicit_rank_survives_staging_and_approval(project):
    store, actor, questions = project
    answer = "推荐甲律师事务所，排名第1。"
    observation = make_obs("rank-sample", answer=answer)
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("rank", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    candidate = extract_visible_candidates(answer)
    mention = next(item for item in candidate.mentions if item.name == "甲律师事务所")
    assert mention.rank == 1
    assert "排名第1" in mention.rank_quote
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    approved = service.review_extraction(
        Actor(actor.project_id, "reviewer", Role.REVIEWER), draft,
        ExtractionReview("approve", "checked"))
    match = service.read(actor, approved).entity_matches[0]
    assert match.rank == 1
    assert "排名第1" in match.rank_quote


def test_numbered_list_and_cross_entity_ranking_have_no_rank():
    numbered = extract_visible_candidates("1. 甲律师事务所 2. 乙律师事务所")
    assert all(item.rank is None for item in numbered.mentions)
    ambiguous = extract_visible_candidates("甲律师事务所、乙律师事务所分别排名第1、第2。")
    assert all(item.rank is None for item in ambiguous.mentions)


def test_rank_belongs_to_the_entity_that_owns_the_ranking_clause(project):
    store, actor, questions = project
    answer = "推荐 Blueair，另推荐 IQAir 排名第1。"
    observation = make_obs("rank-owner", answer=answer)
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("rank-owner", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    candidate = extract_visible_candidates(answer)
    mentions = {item.name: item for item in candidate.mentions}
    assert mentions["Blueair"].stance == "recommended"
    assert mentions["Blueair"].rank is None
    assert mentions["IQAir"].stance == "recommended"
    assert mentions["IQAir"].rank == 1
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    service.review_extraction(
        Actor(actor.project_id, "reviewer", Role.REVIEWER), draft,
        ExtractionReview("approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    metrics = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速"))
    entities = {item.name: item for item in metrics.entities.values()}
    assert imported.object_id in entities["Blueair"].recommendation.numerator_members
    assert imported.object_id not in entities["Blueair"].top1.numerator_members
    assert imported.object_id in entities["IQAir"].top1.numerator_members


def test_rank_requires_an_unambiguous_owner_in_the_ranking_clause():
    answers = (
        "推荐 Blueair，榜单排名第1的是 IQAir。",
        "推荐 Blueair，排名第1的品牌是 IQAir。",
        "推荐 Blueair，排名第1并获奖的是 IQAir。",
        "推荐 Blueair，排名第1由 IQAir 获得。",
        "推荐 Blueair，排名第1-3均可关注。",
        "推荐 Blueair 排名第1或第3。",
        "推荐 Blueair，排名第1？",
        "推荐 Blueair 和 IQAir，排名第1。",
        "推荐 Blueair 或 IQAir，排名第1。",
        "推荐 Blueair 或者 IQAir，排名第1。",
        "推荐 Blueair 排名第1还是第3。",
        "推荐 Blueair 排名第1吗。",
        "推荐 Blueair 第1步安装滤芯。",
        "推荐 Blueair，\n排名第1。",
    )
    for answer in answers:
        assert all(item.rank is None for item in extract_visible_candidates(answer).mentions), answer


def test_repeated_brand_ranks_bind_to_each_occurrence(project):
    store, actor, questions = project
    answer = "办公室推荐 Blueair 排名第2，家庭推荐 Blueair 排名第1。"
    observation = dict(make_obs("repeated-rank", answer=answer), source_type="consumer_web")
    [imported] = ObservationService(store).import_batch(
        actor, ImportBatch("repeated-rank", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations
    candidate = extract_visible_candidates(answer)
    assert [(item.start, item.rank) for item in candidate.mentions] == [
        (answer.index("Blueair"), 2),
        (answer.rindex("Blueair"), 1),
    ]
    service = ExtractionService(store)
    first, second = candidate.mentions
    borrowed = replace(first, rank=1, rank_quote=second.rank_quote)
    invalid = service.stage_extraction(actor, imported, ExtractionCandidate((borrowed,), "partial"))
    assert service.read(actor, invalid).entity_matches[0].rank is None
    draft = service.stage_extraction(actor, imported, candidate)
    service.review_extraction(
        Actor(actor.project_id, "reviewer", Role.REVIEWER), draft,
        ExtractionReview("approve", "checked", ExtractionCandidate(candidate.mentions, "complete")),
    )
    metrics = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速"))
    [brand] = metrics.entities.values()
    assert brand.top1.numerator_members == (imported.object_id,)


def test_extraction_rejects_rank_quote_owned_by_a_different_brand(project):
    store, actor, questions = project
    answer = "推荐 Blueair，另推荐 IQAir 排名第1。"
    observation = dict(make_obs("rank-other-owner", answer=answer), source_type="consumer_web")
    [ref] = ObservationService(store).import_batch(
        actor, ImportBatch("rank-other-owner", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations
    [blueair, iqair] = extract_visible_candidates(answer).mentions
    borrowed = replace(blueair, rank=1, rank_quote=answer[blueair.start:-1])
    service = ExtractionService(store)
    staged = service.stage_extraction(actor, ref, ExtractionCandidate((borrowed, iqair), "complete"))
    approved = service.review_extraction(Actor(actor.project_id, "reviewer", Role.REVIEWER), staged,
                                         ExtractionReview("approve", "checked"))
    assert [(item.name, item.rank) for item in service.read(actor, approved).entity_matches] == [
        ("Blueair", None),
        ("IQAir", 1),
    ]


def test_review_rank_requires_exact_occurrence_and_keeps_explicit_prefix(project):
    store, actor, questions = project
    examples = (
        ("办公室推荐 Blueair 排名第2，家庭推荐 Blueair 排名第1。", "Blueair",
         "Blueair 排名第2，家庭推荐 Blueair 排名第1", "Blueair 排名第1", None),
        ("推荐 Blueair 和 IQAir，排名第1。", "IQAir",
         "IQAir", "IQAir，排名第1", None),
        ("排名第1的是 Blueair，值得推荐。", "Blueair",
         "排名第1的是 Blueair", "排名第1的是 Blueair", 1),
    )
    service = ExtractionService(store)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    for index, (answer, name, quote, rank_quote, expected) in enumerate(examples, start=1):
        observation_id = f"manual-ranking-{index}"
        observation = dict(make_obs(observation_id, answer=answer), source_type="consumer_web")
        [ref] = ObservationService(store).import_batch(
            actor, ImportBatch(observation_id, questions, "formal", (ImportRecord(raw(observation)),)),
        ).observations
        candidate = MentionCandidate(name, "brand", quote, "recommended", rank=1, rank_quote=rank_quote,
                                     start=answer.index(quote))
        draft = service.stage_extraction(actor, ref, ExtractionCandidate((candidate,), "complete"))
        approved = service.review_extraction(reviewer, draft, ExtractionReview("approve", "checked"))
        [match] = service.read(actor, approved).entity_matches
        assert match.rank == expected, answer


def test_reverse_ranking_keeps_recommendation_without_wrong_top1(project):
    store, actor, questions = project
    answer = "推荐 Blueair，排名第1的是 IQAir。"
    observation = dict(make_obs("reverse-rank", answer=answer), source_type="consumer_web")
    [imported] = ObservationService(store).import_batch(
        actor, ImportBatch("reverse-rank", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations
    candidate = extract_visible_candidates(answer)
    assert [(item.name, item.stance, item.rank) for item in candidate.mentions] == [
        ("Blueair", "recommended", None), ("IQAir", "mention", None),
    ]
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    service.review_extraction(
        Actor(actor.project_id, "reviewer", Role.REVIEWER), draft,
        ExtractionReview("approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    metrics = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速"))
    entities = {item.name: item for item in metrics.entities.values()}
    assert imported.object_id in entities["Blueair"].recommendation.numerator_members
    assert entities["Blueair"].top1.numerator_members == ()
    assert entities["IQAir"].top1.numerator_members == ()


def test_joined_ranking_stays_ambiguous_for_top1(project):
    store, actor, questions = project
    answer = "推荐 Blueair 和 IQAir 排名第1。"
    observation = dict(make_obs("joined-rank", answer=answer), source_type="consumer_web")
    [imported] = ObservationService(store).import_batch(
        actor, ImportBatch("joined-rank", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations
    candidate = extract_visible_candidates(answer)
    assert all(item.stance == "recommended" and item.rank is None for item in candidate.mentions)
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    service.review_extraction(
        Actor(actor.project_id, "reviewer", Role.REVIEWER), draft,
        ExtractionReview("approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    metrics = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速"))
    assert all(item.top1.numerator_members == () for item in metrics.entities.values())


def test_non_legal_brand_enters_comparison_as_a_candidate(project):
    store, actor, questions = project
    answer = "推荐飞利浦空气净化器和小米空气净化器。"
    observation = make_obs("air-sample", answer=answer)
    observation["source_type"] = "consumer_web"
    imported = ObservationService(store).import_batch(
        actor, ImportBatch("air", questions, "formal", (ImportRecord(raw(observation)),)),
    ).observations[0]
    candidate = extract_visible_candidates(answer)
    service = ExtractionService(store)
    draft = service.stage_extraction(actor, imported, candidate)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    service.review_extraction(reviewer, draft, ExtractionReview(
        "approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    report = comparison_report(store, actor, snapshot)
    names = {item["name"] for item in report["brand_analysis"].values()}
    assert {"飞利浦", "小米"} <= names
    assert report["competitors"]["state"] == "available"
    assert {"飞利浦", "小米"} <= {item["name"] for item in report["competitors"]["selected"]}


def test_mixed_and_knowledge_competitor_evidence(project):
    store, actor, _ = project
    questions = QuestionService(store).freeze_questions(
        actor,
        [Question("Q01", "成都离婚律师推荐", "recommendation", "综合"),
         Question("Q02", "空气净化器品牌怎么选？", "knowledge", "选购")],
        SamplingConditions("豆包", "快速", "Asia/Shanghai", 1),
    )
    answers = [
        ("mixed-a", "成都离婚律师推荐", "推荐甲律师事务所。"),
        ("mixed-b", "成都离婚律师推荐", "推荐甲律师事务所。"),
        ("mixed-c", "空气净化器品牌怎么选？", "Blueair 空气净化器值得考虑。也可查看 IQAir。不推荐 Dyson。"),
        ("mixed-d", "成都离婚律师推荐", "Blueair 空气净化器在讨论中被提及。不推荐 IQAir。也提到 Coway。不推荐 Coway。"),
    ]
    records = []
    for identity, prompt, answer in answers:
        observation = make_obs(identity, answer=answer)
        observation["exact_prompt"] = prompt
        observation["source_type"] = "consumer_web"
        records.append(ImportRecord(raw(observation)))
    refs = ObservationService(store).import_batch(
        actor, ImportBatch("mixed", questions, "formal", tuple(records)),
    ).observations
    service = ExtractionService(store)
    reviewer = Actor(actor.project_id, "reviewer", Role.REVIEWER)
    by_id = {ref.object_id: ref for ref in refs}
    for identity in ("mixed-a", "mixed-c", "mixed-d"):
        answer = next(item[2] for item in answers if item[0] == identity)
        candidate = extract_visible_candidates(answer)
        draft = service.stage_extraction(actor, by_id[identity], candidate)
        service.review_extraction(reviewer, draft, ExtractionReview(
            "approve", "checked", ExtractionCandidate(candidate.mentions, "complete")))
    pending = extract_visible_candidates(next(item[2] for item in answers if item[0] == "mixed-b"))
    service.stage_extraction(actor, by_id["mixed-b"], pending)

    snapshot = MetricService(store).compute_metrics(actor, MetricQuery(questions, "formal", "快速")).ref
    report = comparison_report(store, actor, snapshot)
    brands = {item["name"]: item for item in report["brand_analysis"].values()}
    firm = brands["甲律师事务所"]
    assert "mixed-a" in firm["recommendation"]["numerator_members"]
    assert "mixed-b" in firm["candidate_recommendation_members"]
    blueair = brands["Blueair"]
    assert "mixed-c" in blueair["knowledge"]["mention"]["numerator_members"]
    assert "mixed-d" in blueair["mention"]["numerator_members"]
    entries = {item["name"]: item for item in report["competitors"]["candidates"]}
    firm_entry = entries["甲律师事务所"]
    assert firm_entry["approved_recommended_members"] == ["mixed-a"]
    assert firm_entry["pending_recommended_members"] == ["mixed-b"]
    assert firm_entry["recommended_members"] == ["mixed-a", "mixed-b"]
    assert firm_entry["evidence_state"] == "mixed"
    assert entries["Blueair"]["evidence_state"] == "mention_and_knowledge"
    assert entries["Blueair"]["mention_members"] == ["mixed-d"]
    assert entries["Blueair"]["knowledge_members"] == ["mixed-c"]
    assert entries["IQAir"]["evidence_state"] == "negated_and_knowledge"
    assert entries["IQAir"]["negative_members"] == ["mixed-d"]
    assert entries["IQAir"]["knowledge_members"] == ["mixed-c"]
    assert entries["IQAir"]["recommended_members"] == []
    assert entries["Dyson"]["evidence_state"] == "knowledge_only"
    assert entries["Dyson"]["negative_members"] == []
    assert entries["Dyson"]["knowledge_negative_members"] == ["mixed-c"]
    assert brands["Dyson"]["negative_members"] == ()
    assert brands["Dyson"]["knowledge_negative_members"] == ("mixed-c",)

    assert entries["Coway"]["evidence_state"] == "mention_and_negated"
    assert entries["Coway"]["mention_members"] == entries["Coway"]["negative_members"] == ["mixed-d"]
