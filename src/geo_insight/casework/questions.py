from dataclasses import asdict, dataclass
import json
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store


Q01_PROMPT = "成都离婚律师推荐"


@dataclass(frozen=True)
class Question:
    question_id: str
    prompt: str
    kind: Literal["recommendation", "knowledge"]
    intent: str


@dataclass(frozen=True)
class SamplingConditions:
    platform: str
    mode: str
    timezone: str
    repetitions: int
    session_protocol: str = "new_session"
    window_start: str | None = None
    window_end: str | None = None
    protocol_digest: str | None = None


@dataclass(frozen=True)
class QuestionSet:
    questions: tuple[Question, ...]
    conditions: SamplingConditions


class QuestionService:
    def __init__(self, store: Store) -> None:
        self.store = store

    def freeze_questions(
        self, actor: Actor, questions: list[Question], conditions: SamplingConditions, *, seed: str | None = None
    ) -> Ref:
        require_role(actor, Role.OPERATOR)
        ids = {question.question_id for question in questions}
        core = next((question for question in questions if question.question_id == "Q01"), None)
        if seed is None:
            if core is None or core.prompt != Q01_PROMPT or core.kind != "recommendation":
                raise ValueError("Q01 must preserve its original recommendation prompt")
        elif not seed.strip() or core is None or core.prompt != seed or questions[0] != core:
            raise ValueError("Q01 must preserve the original seed and start the question set")
        if len(ids) != len(questions) or len({question.prompt for question in questions}) != len(questions) or any(
            not question.question_id.strip()
            or not question.prompt.strip()
            or not question.intent.strip()
            or question.kind not in {"recommendation", "knowledge"}
            for question in questions
        ):
            raise ValueError("Question IDs and exact prompts must be unique, and question fields valid")
        if conditions.repetitions < 1 or not conditions.platform.strip() or not conditions.mode.strip():
            raise ValueError("Invalid sampling conditions")
        try:
            ZoneInfo(conditions.timezone)
        except ZoneInfoNotFoundError as error:
            raise ValueError("Unknown time zone") from error
        payload = json.dumps(
            asdict(QuestionSet(tuple(questions), conditions)),
            ensure_ascii=False,
            sort_keys=True,
        )
        with self.store.transaction() as con:
            latest = con.execute(
                """SELECT revision, canonical_json FROM question_sets
                   WHERE project_id=? ORDER BY revision DESC LIMIT 1""",
                (actor.project_id,),
            ).fetchone()
            if latest is not None and latest["canonical_json"] == payload:
                return Ref(actor.project_id, "question_set", "sampling", latest["revision"])
            revision = 1 if latest is None else latest["revision"] + 1
            con.execute("INSERT INTO question_sets VALUES (?, ?, ?)", (actor.project_id, revision, payload))
        return Ref(actor.project_id, "question_set", "sampling", revision)

    def read(self, actor: Actor, ref: Ref) -> QuestionSet:
        require_project(actor, ref.project_id)
        if ref.kind != "question_set" or ref.object_id != "sampling":
            raise LookupError("Not a question set reference")
        with self.store.connection() as con:
            row = con.execute(
                "SELECT canonical_json FROM question_sets WHERE project_id=? AND revision=?",
                (ref.project_id, ref.revision),
            ).fetchone()
        if row is None:
            raise LookupError("Question set revision is missing")
        payload = json.loads(row["canonical_json"])
        return QuestionSet(
            tuple(Question(**question) for question in payload["questions"]),
            SamplingConditions(**payload["conditions"]),
        )
