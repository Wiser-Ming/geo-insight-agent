from collections import defaultdict, deque
from dataclasses import dataclass
from sqlite3 import Connection
from typing import Literal

from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store

Relation = Literal["derived_from", "supported_by", "contains"]
Direction = Literal["sources", "dependents"]


@dataclass(frozen=True)
class EvidenceEdge:
    child: Ref
    parent: Ref
    relation: str


@dataclass(frozen=True)
class TraceResult:
    refs: tuple[Ref, ...]
    edges: tuple[EvidenceEdge, ...]


class LineageService:
    def __init__(self, store: Store) -> None:
        self.store = store

    def link(self, actor: Actor, child: Ref, parent: Ref, relation: Relation) -> None:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        with self.store.transaction() as con:
            self.add_edge(con, actor, child, parent, relation)

    def add_edge(self, con: Connection, actor: Actor, child: Ref, parent: Ref, relation: Relation) -> None:
        require_project(actor, child.project_id)
        require_project(actor, parent.project_id)
        if relation not in {"derived_from", "supported_by", "contains"}:
            raise ValueError("Unknown evidence relation")
        self._require_ref(con, child)
        self._require_ref(con, parent)
        if child == parent or child in self._trace(con, parent, "sources").refs:
            raise ValueError("Evidence link would create a cycle")
        con.execute(
            "INSERT INTO lineage_edges VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (actor.project_id, child.kind, child.object_id, child.revision,
             parent.kind, parent.object_id, parent.revision, relation),
        )

    def trace(self, actor: Actor, obj: Ref, direction: Direction) -> TraceResult:
        require_project(actor, obj.project_id)
        if direction not in {"sources", "dependents"}:
            raise ValueError("Unknown trace direction")
        with self.store.connection() as con:
            self._require_ref(con, obj)
            return self._trace(con, obj, direction)

    def _trace(self, con: Connection, root: Ref, direction: Direction) -> TraceResult:
        adjacency = defaultdict(list)
        for row in con.execute("SELECT * FROM lineage_edges WHERE project_id=? ORDER BY child_kind, child_id, child_revision, parent_kind, parent_id, parent_revision, relation",
                               (root.project_id,)):
            edge = EvidenceEdge(
                Ref(root.project_id, row["child_kind"], row["child_id"], row["child_revision"]),
                Ref(root.project_id, row["parent_kind"], row["parent_id"], row["parent_revision"]),
                row["relation"],
            )
            adjacency[edge.child if direction == "sources" else edge.parent].append(edge)
        seen = {root}
        queue = deque([root])
        refs = []
        edges = []
        while queue:
            for edge in adjacency[queue.popleft()]:
                edges.append(edge)
                other = edge.parent if direction == "sources" else edge.child
                if other not in seen:
                    seen.add(other)
                    refs.append(other)
                    queue.append(other)
        return TraceResult(tuple(refs), tuple(edges))

    def _require_ref(self, con: Connection, ref: Ref) -> None:
        if ref.kind == "question_set" and ref.object_id == "sampling":
            row = con.execute("SELECT 1 FROM question_sets WHERE project_id=? AND revision=?",
                              (ref.project_id, ref.revision)).fetchone()
        elif ref.kind == "observation" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM observations WHERE project_id=? AND observation_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "reference_bundle":
            row = con.execute("SELECT 1 FROM reference_revisions WHERE project_id=? AND observation_id=? AND revision=?",
                              (ref.project_id, ref.object_id, ref.revision)).fetchone()
        elif ref.kind == "extraction":
            row = con.execute("SELECT 1 FROM extraction_revisions WHERE project_id=? AND observation_id=? AND revision=?",
                              (ref.project_id, ref.object_id, ref.revision)).fetchone()
        elif ref.kind == "metrics" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM metric_snapshots WHERE project_id=? AND metric_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "brand_candidate" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM brand_candidates WHERE project_id=? AND candidate_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "diagnosis" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM diagnoses WHERE project_id=? AND diagnosis_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "strategy" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM strategy_decisions WHERE project_id=? AND strategy_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "strategy_override" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM strategy_overrides WHERE project_id=? AND override_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "artifact":
            row = con.execute("SELECT 1 FROM artifact_revisions WHERE project_id=? AND artifact_id=? AND revision=?",
                              (ref.project_id, ref.object_id, ref.revision)).fetchone()
        elif ref.kind == "artifact_review" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM artifact_reviews WHERE project_id=? AND review_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "knowledge_snippet" and ref.revision == 1:
            row = con.execute("SELECT 1 FROM knowledge_snippets WHERE project_id=? AND snippet_id=?",
                              (ref.project_id, ref.object_id)).fetchone()
        elif ref.kind == "raw_evidence" and ref.revision == 1:
            row = con.execute("""SELECT 1 FROM observations WHERE project_id=? AND raw_digest=?
                              UNION ALL SELECT 1 FROM reference_revisions WHERE project_id=? AND raw_digest=?
                              UNION ALL SELECT 1 FROM observations, json_each(attachment_digests)
                                  WHERE project_id=? AND json_each.value=?
                              UNION ALL SELECT 1 FROM public_source_reads WHERE project_id=? AND raw_digest=?
                              UNION ALL SELECT 1 FROM search_receipts WHERE project_id=? AND raw_digest=?
                              UNION ALL SELECT 1 FROM knowledge_run_bundles WHERE project_id=? AND raw_digest=?
                              UNION ALL SELECT 1 FROM business_search_receipts WHERE project_id=? AND raw_digest=? LIMIT 1""",
                              (ref.project_id, ref.object_id) * 7).fetchone()
        elif ref.kind == "channel":
            row = con.execute("SELECT 1 FROM channel_evidence WHERE project_id=? AND channel_id=? AND revision=?",
                              (ref.project_id, ref.object_id, ref.revision)).fetchone()
        elif ref.kind == "collection_delivery":
            row = con.execute("SELECT 1 FROM collection_delivery_revisions WHERE project_id=? AND run_id=? AND revision=?",
                              (ref.project_id, ref.object_id, ref.revision)).fetchone()
        else:
            row = None
        if row is None:
            raise LookupError("Evidence reference is not registered for this project and revision")
