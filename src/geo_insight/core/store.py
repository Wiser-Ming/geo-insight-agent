from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3

from geo_insight.core.access import Actor, Role


INITIAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS project_members (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    actor_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator', 'reviewer', 'reader')),
    PRIMARY KEY (project_id, actor_id)
);
CREATE TABLE IF NOT EXISTS question_sets (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    revision INTEGER NOT NULL CHECK (revision > 0),
    canonical_json TEXT NOT NULL,
    PRIMARY KEY (project_id, revision)
);
"""


OBSERVATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    observation_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    question_revision INTEGER NOT NULL,
    cohort TEXT NOT NULL,
    source_type TEXT NOT NULL,
    status TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    mode TEXT NOT NULL,
    raw_digest TEXT NOT NULL,
    attachment_digests TEXT NOT NULL,
    PRIMARY KEY (project_id, observation_id),
    FOREIGN KEY (project_id, question_revision) REFERENCES question_sets(project_id, revision)
);
CREATE TABLE IF NOT EXISTS reference_revisions (
    project_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    raw_digest TEXT NOT NULL,
    PRIMARY KEY (project_id, observation_id, revision),
    FOREIGN KEY (project_id, observation_id) REFERENCES observations(project_id, observation_id)
);
CREATE TABLE IF NOT EXISTS import_requests (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    request_key TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    observation_ids TEXT NOT NULL,
    PRIMARY KEY (project_id, request_key)
);
"""


EXTRACTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS extraction_revisions (
    project_id TEXT NOT NULL,
    observation_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    state TEXT NOT NULL,
    payload TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    review_note TEXT,
    PRIMARY KEY (project_id, observation_id, revision),
    FOREIGN KEY (project_id, observation_id) REFERENCES observations(project_id, observation_id)
);
"""


METRICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS metric_snapshots (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    metric_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, metric_id)
);
CREATE TABLE IF NOT EXISTS lineage_edges (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    child_kind TEXT NOT NULL,
    child_id TEXT NOT NULL,
    child_revision INTEGER NOT NULL,
    parent_kind TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    parent_revision INTEGER NOT NULL,
    relation TEXT NOT NULL,
    PRIMARY KEY (project_id, child_kind, child_id, child_revision,
                 parent_kind, parent_id, parent_revision, relation)
);
"""


CASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS brand_candidates (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    candidate_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, candidate_id)
);
"""


PUBLIC_SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS public_source_reads (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    raw_digest TEXT NOT NULL,
    requested_url TEXT NOT NULL,
    final_url TEXT NOT NULL,
    media_type TEXT NOT NULL,
    PRIMARY KEY (project_id, raw_digest, requested_url)
);
"""


RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    run_id TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    policy TEXT NOT NULL,
    policy_digest TEXT NOT NULL,
    overrun INTEGER NOT NULL,
    PRIMARY KEY (project_id, run_id)
);
CREATE TABLE IF NOT EXISTS run_tasks (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, task_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
CREATE TABLE IF NOT EXISTS run_attempts (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL,
    timeout REAL NOT NULL,
    seconds REAL NOT NULL,
    tokens INTEGER NOT NULL,
    cost INTEGER NOT NULL,
    detail TEXT,
    result TEXT,
    PRIMARY KEY (project_id, run_id, action_id),
    FOREIGN KEY (project_id, run_id, task_id) REFERENCES run_tasks(project_id, run_id, task_id)
);
CREATE TABLE IF NOT EXISTS run_events (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, seq),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
"""


PLAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS plan_versions (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, version),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
"""


DIAGNOSIS_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnoses (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    diagnosis_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, diagnosis_id)
);
"""

STRATEGY_SCHEMA = """
CREATE TABLE IF NOT EXISTS strategy_decisions (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    strategy_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, strategy_id)
);
CREATE TABLE IF NOT EXISTS strategy_overrides (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    override_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, override_id)
);
"""

ARTIFACT_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifact_revisions (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    artifact_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    state TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, artifact_id, revision)
);
CREATE TABLE IF NOT EXISTS artifact_reviews (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    request_key TEXT NOT NULL,
    review_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, request_key),
    UNIQUE (project_id, review_id)
);
"""

WORKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_queue (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    owner TEXT,
    lease_until TEXT,
    fence INTEGER NOT NULL DEFAULT 0,
    cursor INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
CREATE TABLE IF NOT EXISTS worker_effects (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    effect_seq INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, action_id),
    UNIQUE (project_id, run_id, effect_seq),
    FOREIGN KEY (project_id, run_id) REFERENCES worker_queue(project_id, run_id)
);
"""

INTAKE_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_intents (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    intent_id TEXT NOT NULL,
    creator TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    request_key TEXT,
    result TEXT,
    PRIMARY KEY (project_id, intent_id),
    UNIQUE (project_id, request_key)
);
"""

WORK_QUEUE_STATUS_SCHEMA = "ALTER TABLE worker_queue ADD COLUMN work_state TEXT NOT NULL DEFAULT 'queued';"

FENCED_WORKER_SCHEMA = """
ALTER TABLE worker_queue ADD COLUMN queued_generation INTEGER NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS research_tool_results (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    checked INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, run_id, action_id),
    FOREIGN KEY (project_id, run_id, action_id) REFERENCES run_attempts(project_id, run_id, action_id)
);
"""


KNOWLEDGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_snippets (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    snippet_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    region TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, snippet_id)
);
CREATE INDEX IF NOT EXISTS knowledge_domain ON knowledge_snippets(project_id, domain, region, valid_from);
"""

SEARCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS search_receipts (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    raw_digest TEXT NOT NULL,
    provider TEXT NOT NULL,
    queried_at TEXT NOT NULL,
    public_query TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
"""

CLAIM_SCHEMA = """
CREATE TABLE IF NOT EXISTS claim_checks (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    artifact_id TEXT NOT NULL,
    artifact_revision INTEGER NOT NULL,
    claim_id TEXT NOT NULL,
    check_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (project_id, check_id),
    FOREIGN KEY (project_id, artifact_id, artifact_revision) REFERENCES artifact_revisions(project_id, artifact_id, revision)
);
CREATE TABLE IF NOT EXISTS owner_reviews (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    artifact_id TEXT NOT NULL,
    artifact_revision INTEGER NOT NULL,
    actor_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    note TEXT NOT NULL,
    PRIMARY KEY (project_id, artifact_id, artifact_revision),
    FOREIGN KEY (project_id, artifact_id, artifact_revision) REFERENCES artifact_revisions(project_id, artifact_id, revision)
);
"""


class Store:
    def __init__(self, path: Path, transaction_guard=None) -> None:
        self.path = path
        self._transaction_guard = transaction_guard

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
            yield con
        finally:
            con.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connection() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                if self._transaction_guard is not None:
                    self._transaction_guard(con)
                yield con
                if self._transaction_guard is not None:
                    self._transaction_guard(con)
            except BaseException:
                con.rollback()
                raise
            else:
                con.commit()

    def init_project(self, project_id: str) -> Actor:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", project_id):
            raise ValueError("Project ID must be 1–64 letters, digits, underscores or hyphens")
        with self.transaction() as con:
            con.execute("INSERT INTO projects VALUES (?) ON CONFLICT DO NOTHING", (project_id,))
            con.execute(
                "INSERT INTO project_members VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (project_id, "local-operator", Role.OPERATOR),
            )
        return self.local_actor(project_id)

    def local_actor(self, project_id: str) -> Actor:
        return self.member_actor(project_id, "local-operator")

    def member_actor(self, project_id: str, actor_id: str) -> Actor:
        with self.connection() as con:
            row = con.execute(
                "SELECT role FROM project_members WHERE project_id=? AND actor_id=?",
                (project_id, actor_id),
            ).fetchone()
        if row is None:
            raise PermissionError("Account is not assigned to this local project")
        return Actor(project_id, actor_id, Role(row["role"]))


def open_store(path: Path) -> Store:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    store = Store(path)
    with store.connection() as con:
        con.execute("PRAGMA journal_mode=WAL")
        version = con.execute("PRAGMA user_version").fetchone()[0]
        migrations = (INITIAL_SCHEMA, OBSERVATION_SCHEMA, EXTRACTION_SCHEMA, METRICS_SCHEMA, CASE_SCHEMA,
                      PUBLIC_SOURCE_SCHEMA, RUN_SCHEMA, PLAN_SCHEMA, DIAGNOSIS_SCHEMA, STRATEGY_SCHEMA, ARTIFACT_SCHEMA,
                      WORKER_SCHEMA, INTAKE_SCHEMA, WORK_QUEUE_STATUS_SCHEMA, FENCED_WORKER_SCHEMA, KNOWLEDGE_SCHEMA,
                      SEARCH_SCHEMA, CLAIM_SCHEMA, """
CREATE TABLE IF NOT EXISTS consumed_probe_grants (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    provider TEXT NOT NULL,
    grant_id TEXT NOT NULL,
    PRIMARY KEY (project_id, provider, grant_id)
);
""", """
CREATE TABLE collection_runs (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    plan TEXT NOT NULL,
    mode TEXT NOT NULL,
    approval_digest TEXT,
    account_alias TEXT,
    request_digest TEXT,
    state TEXT NOT NULL DEFAULT 'running',
    lease_id TEXT,
    lease_until TEXT,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
CREATE TABLE collection_slots (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempt INTEGER NOT NULL DEFAULT 0,
    intent_at TEXT,
    session_key TEXT,
    private_session TEXT,
    failure TEXT,
    observation_id TEXT,
    response BLOB,
    reference_bundle BLOB,
    screenshot BLOB,
    PRIMARY KEY (project_id, run_id, slot_id),
    UNIQUE (project_id, run_id, position),
    UNIQUE (project_id, run_id, session_key),
    FOREIGN KEY (project_id, run_id) REFERENCES collection_runs(project_id, run_id)
);
""", """
CREATE TABLE collection_research (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    metric_id TEXT NOT NULL,
    result TEXT,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES collection_runs(project_id, run_id),
    FOREIGN KEY (project_id, metric_id) REFERENCES metric_snapshots(project_id, metric_id)
);
""", """
ALTER TABLE collection_research ADD COLUMN delivery TEXT;
""", """
ALTER TABLE collection_runs ADD COLUMN last_outcome TEXT;
""", """
CREATE TABLE IF NOT EXISTS recovery_cursors (
    project_id TEXT PRIMARY KEY,
    last_rowid INTEGER NOT NULL DEFAULT 0
);
""", """
CREATE TABLE IF NOT EXISTS channel_evidence (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    channel_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    payload TEXT NOT NULL,
    target_scope TEXT,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (project_id, channel_id, revision)
);
""", """
CREATE INDEX IF NOT EXISTS channel_evidence_by_target
    ON channel_evidence(project_id, channel_id, target_scope, revision);
CREATE TABLE IF NOT EXISTS channel_registration_requests (
    project_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    target_scope TEXT NOT NULL,
    request_key TEXT NOT NULL,
    digest TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (project_id, channel_id, target_scope, request_key),
    FOREIGN KEY (project_id, channel_id, revision) REFERENCES channel_evidence(project_id, channel_id, revision)
);
CREATE TABLE IF NOT EXISTS public_source_provenance (
    project_id TEXT NOT NULL,
    raw_digest TEXT NOT NULL,
    requested_url TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    PRIMARY KEY (project_id, raw_digest, requested_url)
);
""", """
CREATE TABLE IF NOT EXISTS collection_delivery_revisions (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    payload TEXT NOT NULL,
    bundle TEXT,
    content_digest TEXT,
    created_at TEXT,
    PRIMARY KEY (project_id, run_id, revision),
    FOREIGN KEY (project_id, run_id) REFERENCES collection_research(project_id, run_id)
);
INSERT INTO collection_delivery_revisions(project_id,run_id,revision,payload)
    SELECT project_id,run_id,1,delivery FROM collection_research
    WHERE CASE WHEN json_valid(delivery) THEN json_type(delivery,'$.report')='object' ELSE 0 END;
""", """
CREATE TABLE IF NOT EXISTS live_agent_runs (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    model TEXT NOT NULL,
    seed TEXT NOT NULL,
    intent TEXT,
    PRIMARY KEY (project_id, run_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
CREATE TABLE IF NOT EXISTS live_model_steps (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, action_id),
    FOREIGN KEY (project_id, run_id) REFERENCES live_agent_runs(project_id, run_id)
);
""", """
CREATE TABLE IF NOT EXISTS knowledge_run_bundles (
    project_id TEXT NOT NULL REFERENCES projects(project_id),
    raw_digest TEXT NOT NULL,
    run_id TEXT NOT NULL,
    knowledge_base_version TEXT NOT NULL,
    PRIMARY KEY (project_id, raw_digest)
);
""", """
CREATE TABLE IF NOT EXISTS business_search_receipts (
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    action_id TEXT NOT NULL,
    raw_digest TEXT NOT NULL,
    provider TEXT NOT NULL,
    queried_at TEXT,
    public_query TEXT NOT NULL,
    PRIMARY KEY (project_id, run_id, action_id),
    FOREIGN KEY (project_id, run_id) REFERENCES runs(project_id, run_id)
);
INSERT OR IGNORE INTO business_search_receipts
    SELECT project_id,run_id,action_id,json_extract(payload,'$.evidence_refs[0].object_id'),
           'deepseek_search',json_extract(payload,'$.data.queried_at'),json_extract(payload,'$.data.query')
    FROM research_tool_results WHERE json_extract(payload,'$.data.provider')='deepseek_search'
      AND json_extract(payload,'$.evidence_refs[0].kind')='raw_evidence';
""")
        if version > len(migrations):
            raise RuntimeError(f"Unsupported database schema version: {version}")
        for revision in range(version + 1, len(migrations) + 1):
            con.executescript(
                "BEGIN IMMEDIATE;\n" + migrations[revision - 1]
                + f"\nPRAGMA user_version={revision};\nCOMMIT;"
            )
        _ensure_columns(con, "collection_slots", (
            ("intent_approval_digest", "TEXT"),
            ("intent_account_alias", "TEXT"),
            ("intent_account_identity_sha256", "TEXT"),
        ))
        _ensure_columns(con, "collection_runs", (("account_identity_sha256", "TEXT"),))
        _backfill_intent_bindings(con)
    return store


def _backfill_intent_bindings(con) -> None:
    """Freeze approval/account bindings that are still provable for legacy submission intents.

    A run that never renewed its approval still holds the binding that was live when the intent was
    written.  Anything else stays unverified and is conservatively occupied rather than released.
    """
    rows = con.execute(
        """SELECT s.project_id, s.run_id, s.slot_id, r.approval_digest, r.account_alias
           FROM collection_slots s JOIN collection_runs r USING(project_id, run_id)
           WHERE s.intent_at IS NOT NULL AND s.intent_approval_digest IS NULL""",
    ).fetchall()
    for row in rows:
        renewed = con.execute(
            "SELECT 1 FROM run_events WHERE project_id=? AND run_id=? AND kind='collection_approval_renewed' LIMIT 1",
            (row["project_id"], row["run_id"])).fetchone()
        if renewed or not row["approval_digest"]:
            continue
        con.execute(
            """UPDATE collection_slots SET intent_approval_digest=?, intent_account_alias=?
               WHERE project_id=? AND run_id=? AND slot_id=? AND intent_approval_digest IS NULL""",
            (row["approval_digest"], row["account_alias"], row["project_id"], row["run_id"], row["slot_id"]))


def _ensure_columns(con, table: str, columns: tuple[tuple[str, str], ...]) -> None:
    """Add small, idempotent columns so reopening an existing database stays safe."""
    existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    for name, kind in columns:
        if name in existing:
            continue
        try:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        except sqlite3.OperationalError as error:
            if "duplicate column" not in str(error):
                raise
