from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal
from urllib.parse import urldefrag, urlsplit
from geo_insight.casework.questions import QuestionService
from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService
from geo_insight.evidence.store import EvidenceStore, RawDocument
from geo_insight.security.redaction import is_public_reference_target


Cohort = Literal["exploratory", "formal"]
MAX_RECORD_BYTES = 2 * 1024 * 1024
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_BATCH_BYTES = 64 * 1024 * 1024
SOURCE_TYPES = {"consumer_web", "api_auxiliary", "auxiliary_search", "other_platform", "fixture", "synthetic"}
STATUSES = {"complete", "failed", "refused", "incomplete", "unknown"}


@dataclass(frozen=True)
class ImportRecord:
    original: bytes
    supplement: bytes | None = None
    attachments: tuple[RawDocument, ...] = ()


@dataclass(frozen=True)
class ImportBatch:
    request_key: str
    question_set: Ref
    cohort: Cohort
    records: tuple[ImportRecord, ...]


@dataclass(frozen=True)
class ImportReceipt:
    observations: tuple[Ref, ...]


@dataclass(frozen=True)
class Observation:
    ref: Ref
    question_set: Ref
    question_id: str
    cohort: Cohort
    source_type: str
    status: str
    captured_at: str
    mode: str
    session_fingerprint: str | None
    answer: str
    original: Ref
    reference_original_state: str

    @property
    def eligible_capture(self) -> bool:
        return (
            self.source_type == "consumer_web" and self.status == "complete"
            and bool(self.answer.strip()) and self.session_fingerprint is not None
        )


@dataclass(frozen=True)
class ReferenceView:
    revision: int
    state: str
    panel: tuple[dict, ...]
    inline: tuple[dict, ...]
    original: Ref | None
    panel_state: str | None = None
    inline_state: str | None = None


def _decode(payload: bytes) -> dict:
    if len(payload) > MAX_RECORD_BYTES:
        raise ValueError("Observation JSON exceeds size limit")
    try:
        decoded = json.loads(payload.decode("utf-8-sig"))
    except (ValueError, UnicodeError) as error:
        raise ValueError("Invalid UTF-8 observation JSON") from error
    if not isinstance(decoded, dict):
        raise ValueError("Observation JSON object required")
    return decoded


def _safe_file(root: Path, filename: str, limit: int) -> bytes:
    if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", filename):
        raise ValueError("Invalid attachment or observation filename")
    candidate = root / filename
    if candidate.is_symlink() or candidate.resolve().parent != root or not candidate.is_file():
        raise ValueError("Invalid attachment or observation path")
    with candidate.open("rb") as handle:
        content = handle.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Attachment or observation exceeds size limit")
    return content


def _attachment(content: bytes, file: str) -> RawDocument:
    if file.lower().endswith(".png") and content.startswith(b"\x89PNG\r\n\x1a\n"):
        return RawDocument(content, "image/png", file)
    if file.lower().endswith((".jpg", ".jpeg")) and content.startswith(b"\xff\xd8\xff"):
        return RawDocument(content, "image/jpeg", file)
    if file.lower().endswith(".pdf") and content.startswith(b"%PDF-"):
        return RawDocument(content, "application/pdf", file)
    raise ValueError("Invalid attachment type or file signature")


def _record_digests(record: ImportRecord) -> tuple:
    return (
        sha256(record.original).hexdigest(),
        sha256(record.supplement).hexdigest() if record.supplement is not None else None,
        tuple((doc.media_type, sha256(doc.content).hexdigest()) for doc in record.attachments),
    )


def read_import_directory(directory: Path, question_set: Ref, cohort: Cohort) -> ImportBatch:
    directory = directory.resolve(strict=True)
    files = sorted(p for p in directory.glob("*.json") if not p.name.endswith(".references.json"))
    if not 0 < len(files) <= 128:
        raise ValueError("An import requires 1–128 observation JSON files")
    records = []
    total_bytes = 0
    for path in files:
        original = _safe_file(directory, path.name, MAX_RECORD_BYTES)
        manifest = _decode(original)
        attachments = []
        if not isinstance(manifest.get("attachments", []), list) or len(manifest.get("attachments", [])) > 12:
            raise ValueError("Invalid attachment list")
        for descriptor in manifest.get("attachments", []):
            if not isinstance(descriptor, dict):
                raise ValueError("Invalid attachment descriptor")
            name = descriptor.get("file")
            content = _safe_file(directory, name, MAX_ATTACHMENT_BYTES)
            if "sha256" in descriptor and sha256(content).hexdigest() != descriptor["sha256"]:
                raise ValueError("Attachment hash mismatch")
            attachments.append(_attachment(content, name))
        supplement_name = manifest.get("reference_evidence_file")
        inferred = f"{path.stem}.references.json"
        if supplement_name is None and (directory / inferred).exists():
            supplement_name = inferred
        supplement = None if supplement_name is None else _safe_file(directory, supplement_name, MAX_RECORD_BYTES)
        total_bytes += len(original) + len(supplement or b"") + sum(len(doc.content) for doc in attachments)
        if total_bytes > MAX_BATCH_BYTES:
            raise ValueError("Observation batch exceeds size limit")
        records.append(ImportRecord(original, supplement, tuple(attachments)))
    identity = json.dumps([asdict(question_set), cohort, [_record_digests(record) for record in records]])
    return ImportBatch(sha256(identity.encode()).hexdigest(), question_set, cohort, tuple(records))


def _session_fingerprint(payload: dict) -> str | None:
    opaque = payload.get("session_fingerprint")
    if isinstance(opaque, str) and opaque.strip():
        return sha256(("token:" + opaque.strip()).encode()).hexdigest()
    session = payload.get("private_conversation_url")
    if not isinstance(session, str) or not session.strip():
        return None
    try:
        parsed = urlsplit(session.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
        return None
    if not parsed.path.strip("/"):
        return None
    identity = parsed.hostname.lower().rstrip(".") + parsed.path.rstrip("/")
    return sha256(("path:" + identity).encode()).hexdigest()


def _validate_attachments(data: dict, attachments: tuple[RawDocument, ...]) -> None:
    entries = data.get("attachments", [])
    if not isinstance(entries, list) or len(entries) != len(attachments):
        raise ValueError("Invalid attachment manifest: supplied count does not match")
    names = set()
    for entry, uploaded in zip(entries, attachments):
        if not isinstance(entry, dict):
            raise ValueError("Invalid attachment descriptor")
        name = entry.get("file")
        if (
            not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name)
            or name in {".", ".."} or name.casefold() in names or name != uploaded.name
        ):
            raise ValueError("Invalid attachment name or duplicate")
        names.add(name.casefold())
        if "sha256" in entry and entry["sha256"] != sha256(uploaded.content).hexdigest():
            raise ValueError("Invalid attachment hash")
        if "media_type" in entry and entry["media_type"] != uploaded.media_type:
            raise ValueError("Invalid attachment media type")
        if _attachment(uploaded.content, name).media_type != uploaded.media_type:
            raise ValueError("Invalid attachment signature")


def _validate_observation(payload: dict) -> str:
    observation_id = payload.get("observation_id")
    if not isinstance(observation_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", observation_id):
        raise ValueError("Invalid observation ID")
    if payload.get("source_type") not in SOURCE_TYPES or payload.get("observation_status") not in STATUSES:
        raise ValueError("Invalid observation source or capture status")
    answer = payload.get("answer_markdown", "")
    if not isinstance(answer, str) or (
        payload["observation_status"] == "complete" and not answer.strip()
    ):
        raise ValueError("A complete observation requires answer text")
    expected = payload.get("answer_sha256_utf8")
    if (answer or expected is not None) and sha256(answer.encode()).hexdigest() != expected:
        raise ValueError("Answer hash mismatch")
    for name in ("captured_at", "submitted_at"):
        try:
            timestamp = datetime.fromisoformat(payload[name])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Missing or invalid {name}") from error
        if timestamp.utcoffset() is None:
            raise ValueError("Capture timestamps require a time zone offset")
    if not isinstance(payload.get("displayed_mode"), str) or not payload["displayed_mode"].strip():
        raise ValueError("Capture mode is required (can be 'unknown')")
    if not isinstance(payload.get("timezone"), str) or not payload["timezone"].strip():
        raise ValueError("Capture time zone is required")
    return observation_id


def _validate_supplement(payload: dict, observation_id: str, answer: str) -> None:
    if payload.get("observation_id") != observation_id or type(payload.get("evidence_revision")) is not int or payload["evidence_revision"] < 1:
        raise ValueError("Reference revision does not match observation")
    panel = payload.get("panel_references", [])
    inline = payload.get("inline_markers", [])
    if not isinstance(panel, list) or not isinstance(inline, list):
        raise ValueError("Invalid reference entries")
    targets = {}
    for entry in panel:
        if not isinstance(entry, dict) or type(entry.get("ordinal")) is not int:
            raise ValueError("Invalid reference ordinal")
        if entry["ordinal"] < 1 or entry["ordinal"] in targets:
            raise ValueError("Invalid reference ordinal")
        url = entry.get("url")
        if not isinstance(url, str):
            raise ValueError("Invalid reference URL")
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            raise ValueError("Invalid reference URL")
        targets[entry["ordinal"]] = url
    for marker in inline:
        if not isinstance(marker, dict):
            raise ValueError("Invalid inline reference marker")
        ordinal = marker.get("panel_ordinal")
        if ordinal is not None and (type(ordinal) is not int or ordinal not in targets):
            raise ValueError("Inline reference does not match a panel entry")

    if "panel_state" in payload or "inline_state" in payload:
        states = {"observed", "not_displayed", "unknown"}
        for field, entries in (("panel_state", panel), ("inline_state", inline)):
            state = payload.get(field)
            if not isinstance(state, str) or state not in states:
                raise ValueError("Invalid reference check state")
            if (state == "observed" and not entries) or (state == "not_displayed" and entries):
                raise ValueError("Reference members disagree with check state")
        for entry in panel:
            if (not isinstance(entry.get("title"), str) or not entry["title"].strip()
                    or not is_public_reference_target(entry["url"])):
                raise ValueError("Invalid visible reference entry")
        for marker in inline:
            start, end, text = marker.get("start"), marker.get("end"), marker.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Invalid inline reference marker")
            unresolved = start is None and end is None and payload["inline_state"] == "unknown"
            if not unresolved and (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(answer)
                                   or answer[start:end] != text):
                raise ValueError("Inline reference anchor does not match the saved answer")
            url, ordinal = marker.get("url"), marker.get("panel_ordinal")
            if url is not None and not is_public_reference_target(url):
                raise ValueError("Invalid inline reference target")
            if url is not None and ordinal is not None and urldefrag(url).url != urldefrag(targets[ordinal]).url:
                raise ValueError("Conflicting inline reference targets")


class ObservationService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.evidence = EvidenceStore(store)
        self.lineage = LineageService(store)

    def import_batch(self, actor: Actor, request: ImportBatch) -> ImportReceipt:
        require_role(actor, Role.OPERATOR)
        question_set = QuestionService(self.store).read(actor, request.question_set)
        if request.cohort not in {"exploratory", "formal"} or not 0 < len(request.records) <= 128:
            raise ValueError("Invalid observation import size or cohort")
        if not isinstance(request.request_key, str) or not 0 < len(request.request_key) <= 128:
            raise ValueError("Invalid import request key")
        request_digest = sha256(json.dumps([
            asdict(request.question_set), request.cohort, [_record_digests(record) for record in request.records]
        ]).encode()).hexdigest()
        questions = {question.prompt: question.question_id for question in question_set.questions}
        prepared = []
        total_bytes = 0
        for record in request.records:
            total_bytes += len(record.original) + len(record.supplement or b"") + sum(len(doc.content) for doc in record.attachments)
            if total_bytes > MAX_BATCH_BYTES or len(record.attachments) > 12:
                raise ValueError("Observation batch exceeds size limit")
            for document in record.attachments:
                suffixes = {"image/png": ".png", "image/jpeg": ".jpg", "application/pdf": ".pdf"}
                if len(document.content) > MAX_ATTACHMENT_BYTES or document.media_type not in suffixes:
                    raise ValueError("Invalid attachment size or media type")
                _attachment(document.content, "attachment" + suffixes[document.media_type])
            data = _decode(record.original)
            observation_id = _validate_observation(data)
            _validate_attachments(data, record.attachments)
            if not isinstance(data.get("exact_prompt"), str) or data["exact_prompt"] not in questions:
                raise ValueError("Observation does not match a frozen question")
            supplement = _decode(record.supplement) if record.supplement is not None else None
            if supplement is not None:
                _validate_supplement(supplement, observation_id, data.get("answer_markdown", ""))
            prepared.append((record, data, observation_id, supplement))
        if len({item[2] for item in prepared}) != len(prepared):
            raise ValueError("Repeated observation ID in one batch")
        with self.store.transaction() as con:
            previous = con.execute(
                "SELECT * FROM import_requests WHERE project_id=? AND request_key=?",
                (actor.project_id, request.request_key),
            ).fetchone()
            if previous is not None and previous["payload_digest"] != request_digest:
                raise ValueError("Import request conflict")
            observation_ids = []
            for record, data, key, supplement in prepared:
                original = self.evidence.put_raw(actor, RawDocument(record.original, "application/json"))
                attachments = tuple(self.evidence.put_raw(actor, attachment).object_id for attachment in record.attachments)
                existing = con.execute("SELECT * FROM observations WHERE project_id=? AND observation_id=?", (actor.project_id, key)).fetchone()
                values = (
                    questions[data["exact_prompt"]], request.question_set.revision, request.cohort,
                    data["source_type"], data["observation_status"], data["captured_at"], data["displayed_mode"],
                    original.object_id, json.dumps(attachments),
                )
                if existing is None:
                    con.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (actor.project_id, key, *values))
                elif (
                    existing["raw_digest"] != original.object_id
                    or existing["question_revision"] != request.question_set.revision
                    or existing["cohort"] != request.cohort
                    or existing["attachment_digests"] != json.dumps(attachments)
                ):
                    raise ValueError("Existing immutable observation conflict")
                observation = self._ref(actor, key)
                self.lineage.add_edge(con, actor, observation, request.question_set, "derived_from")
                self.lineage.add_edge(con, actor, observation, original, "supported_by")
                for digest in attachments:
                    ref = Ref(actor.project_id, "raw_evidence", digest, 1)
                    self.lineage.add_edge(con, actor, observation, ref, "supported_by")
                if supplement is not None:
                    evidence = self.evidence.put_raw(actor, RawDocument(record.supplement, "application/json"))
                    revision = supplement["evidence_revision"]
                    con.execute(
                        "INSERT INTO reference_revisions VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, key, revision, evidence.object_id),
                    )
                    inserted = con.execute(
                        "SELECT raw_digest FROM reference_revisions WHERE project_id=? AND observation_id=? AND revision=?",
                        (actor.project_id, key, revision),
                    ).fetchone()
                    if inserted["raw_digest"] != evidence.object_id:
                        raise ValueError("Reference evidence revision conflict")
                    bundle = Ref(actor.project_id, "reference_bundle", key, revision)
                    self.lineage.add_edge(con, actor, bundle, observation, "derived_from")
                    self.lineage.add_edge(con, actor, bundle, evidence, "supported_by")
                observation_ids.append(key)
            con.execute("INSERT INTO import_requests VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, request.request_key, request_digest, json.dumps(observation_ids)))
        return ImportReceipt(tuple(self._ref(actor, key) for key in observation_ids))

    def _ref(self, actor: Actor, key: str) -> Ref:
        return Ref(actor.project_id, "observation", key, 1)

    def read(self, actor: Actor, ref: Ref) -> Observation:
        require_project(actor, ref.project_id)
        if ref.kind != "observation" or ref.revision != 1:
            raise LookupError("Expected observation reference")
        with self.store.connection() as con:
            row = con.execute(
                "SELECT * FROM observations WHERE project_id=? AND observation_id=?",
                (actor.project_id, ref.object_id),
            ).fetchone()
        if row is None:
            raise LookupError("Observation does not exist")
        original = Ref(actor.project_id, "raw_evidence", row["raw_digest"], 1)
        data = _decode(self.evidence.read_raw(actor, original))
        fingerprint = _session_fingerprint(data)
        return Observation(
            ref, Ref(actor.project_id, "question_set", "sampling", row["question_revision"]),
            row["question_id"], row["cohort"], row["source_type"], row["status"], row["captured_at"],
            row["mode"], fingerprint, data.get("answer_markdown", ""), original,
            data.get("visible_citation_state", "not_checked"),
        )

    def list(self, actor: Actor, cohort: Cohort) -> list[Observation]:
        with self.store.connection() as con:
            rows = con.execute(
                "SELECT observation_id FROM observations WHERE project_id=? AND cohort=? ORDER BY observation_id",
                (actor.project_id, cohort),
            ).fetchall()
        return [self.read(actor, self._ref(actor, row["observation_id"])) for row in rows]

    def effective_reference_view(self, actor: Actor, observation: Ref, revision: int | None = None) -> ReferenceView:
        original = self.read(actor, observation)
        with self.store.connection() as con:
            row = con.execute(
                """SELECT revision, raw_digest FROM reference_revisions WHERE project_id=? AND observation_id=?
                   AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1""",
                (actor.project_id, observation.object_id, revision, revision),
            ).fetchone()
        if row is None:
            if revision not in {None, 0}:
                raise LookupError("Reference evidence revision does not exist")
            data = _decode(self.evidence.read_raw(actor, original.original))
            return ReferenceView(0, original.reference_original_state, tuple(data.get("visible_citations", [])), (), None)
        evidence = Ref(actor.project_id, "raw_evidence", row["raw_digest"], 1)
        data = _decode(self.evidence.read_raw(actor, evidence))
        return ReferenceView(row["revision"], data.get("visible_citation_state", "unknown"),
                             tuple(data.get("panel_references", [])), tuple(data.get("inline_markers", [])), evidence,
                             data.get("panel_state"), data.get("inline_state"))
