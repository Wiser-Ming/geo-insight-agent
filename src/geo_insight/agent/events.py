from dataclasses import dataclass
from datetime import datetime, timezone
import json

from geo_insight.core.access import Ref


@dataclass(frozen=True)
class RunEvent:
    sequence: int
    kind: str
    at: str
    data: dict


def append_event(con, run: Ref, kind: str, data: dict) -> RunEvent:
    seq = con.execute("SELECT COALESCE(MAX(seq),0)+1 FROM run_events WHERE project_id=? AND run_id=?",
                      (run.project_id, run.object_id)).fetchone()[0]
    at = datetime.now(timezone.utc).isoformat()
    con.execute("INSERT INTO run_events VALUES (?, ?, ?, ?, ?, ?)",
                (run.project_id, run.object_id, seq, kind, at, json.dumps(data)))
    return RunEvent(seq, kind, at, data)
