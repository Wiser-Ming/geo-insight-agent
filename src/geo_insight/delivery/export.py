import csv
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from geo_insight.analytics.metrics import MetricService
from geo_insight.casework.disclosure import CASE_DISCLAIMER
from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService


@dataclass(frozen=True)
class ExportOptions:
    include_private: bool = False


@dataclass(frozen=True)
class ExportBundle:
    payload: dict

    def write(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        report = json.dumps(self.payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        counts = self.payload["metrics"]
        table = StringIO(newline="")
        writer = csv.writer(table, lineterminator="\n")
        writer.writerow(("group", "eligible", "panel_checked", "inline_checked"))
        for scope, values in counts.items():
            writer.writerow((scope, values["n"], values["panel_checked"], values["inline_checked"]))
        markdown = f"""# GEO 案例摘要

快照 `{self.payload['snapshot']['object_id']}`，采样组 `{self.payload['cohort']}`。

推荐型 {counts['recommendation']['n']} 条，知识型 {counts['knowledge']['n']} 条。

交付状态 `{self.payload['release_status']}`。默认导出保存统计、版本引用及审核状态。

{self.payload['case_disclaimer']}
"""
        content = {"report.json": report, "observation-counts.csv": table.getvalue(), "report.md": markdown}
        manifest = {name: sha256(value.encode()).hexdigest() for name, value in content.items()}
        content["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        for name, value in content.items():
            target = directory / name
            if target.exists() and (target.is_symlink() or target.read_bytes() != value.encode()):
                raise ValueError("Export destination already has different content")
        for name, value in content.items():
            target = directory / name
            if not target.exists():
                with target.open("xb") as stream:
                    stream.write(value.encode())


class ExportService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.metrics = MetricService(store)
        self.lineage = LineageService(store)

    def export_case(self, actor: Actor, snapshot: Ref, config: ExportOptions) -> ExportBundle:
        require_project(actor, snapshot.project_id)
        if config.include_private:
            raise PermissionError("The export scope does not permit original private observations")
        metrics = self.metrics.read_snapshot(actor, snapshot)
        upstream = self.lineage.trace(actor, snapshot, "sources")
        downstream = self.lineage.trace(actor, snapshot, "dependents")
        coverage = {}
        for group, column in (("recommendation", "denominator_members"), ("knowledge", "knowledge_members")):
            ids = set(metrics[column])
            coverage[group] = {"n": len(ids), "members": sorted(ids),
                               "panel_checked": len(ids & set(metrics["panel_checked_members"])),
                               "inline_checked": len(ids & set(metrics["inline_checked_members"]))}
        artifacts = []
        strategies = []
        runs = []
        with self.store.connection() as con:
            for ref in downstream.refs:
                if ref.kind == "artifact":
                    row = con.execute("SELECT state FROM artifact_revisions WHERE project_id=? AND artifact_id=? AND revision=?",
                                      (actor.project_id, ref.object_id, ref.revision)).fetchone()
                    artifacts.append({"ref": asdict(ref), "state": row["state"]})
                elif ref.kind == "strategy":
                    row = con.execute("SELECT payload FROM strategy_decisions WHERE project_id=? AND strategy_id=?",
                                      (actor.project_id, ref.object_id)).fetchone()
                    state = json.loads(row["payload"])
                    strategies.append({"ref": asdict(ref), **{field: state[field] for field in (
                        "gate", "reasons", "score_kind", "full_score", "preliminary_score", "coverage_weight", "missing_scores",
                    )}})
            captured = con.execute("""SELECT r.run_id, r.policy, r.overrun, q.work_state,
                        json_extract(e.data, '$.mode') AS mode,
                        (SELECT MAX(seq) FROM run_events re WHERE re.project_id=r.project_id AND re.run_id=r.run_id) AS trace_end
                    FROM runs r LEFT JOIN worker_queue q ON q.project_id=r.project_id AND q.run_id=r.run_id
                    LEFT JOIN run_events e ON e.project_id=r.project_id AND e.run_id=r.run_id AND e.seq=1
                    WHERE r.project_id=? AND json_extract(r.snapshot, '$.kind')='metrics'
                        AND json_extract(r.snapshot, '$.object_id')=? AND json_extract(r.snapshot, '$.revision')=?
                    ORDER BY r.run_id""", (actor.project_id, snapshot.object_id, snapshot.revision)).fetchall()
            for row in captured:
                runs.append({"run_id": row["run_id"],
                             "mode": row["mode"] if row["mode"] == "local_case_evidence" else "unspecified",
                             "state": row["work_state"] or "recorded", "last_event_sequence": row["trace_end"],
                             "policy_version": json.loads(row["policy"])["version"], "overrun": bool(row["overrun"])})
        current = {}
        for item in artifacts:
            key = item["ref"]["object_id"]
            if key not in current or current[key]["ref"]["revision"] < item["ref"]["revision"]:
                current[key] = item
        if current and all(row["state"] == "approved" for row in current.values()):
            status = "professional_review_complete"
        else:
            status = "pending_professional_review" if artifacts else "partial_case"
        flows = {}
        for name, trace in (("sources", upstream), ("dependents", downstream)):
            flows[name] = [asdict(edge) for edge in trace.edges
                           if edge.child.kind != "raw_evidence" and edge.parent.kind != "raw_evidence"]
        payload = {"schema_version": 1, "snapshot": asdict(snapshot), "cohort": metrics["scope"]["cohort"],
                   "case_disclaimer": CASE_DISCLAIMER,
                   "method_version": metrics["method_version"], "release_status": status, "metrics": coverage,
                   "unresolved_recommendation_annotations": len(metrics["unknown_members"]),
                   "flows": flows, "artifacts": artifacts, "strategies": strategies, "runs": runs, "raw_evidence_shared": False}
        return ExportBundle(payload)
