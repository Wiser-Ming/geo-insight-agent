from dataclasses import dataclass
import json

from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.knowledge.retrieval import DOMAINS, EvidenceSnippet


@dataclass(frozen=True)
class ContextRequest:
    question: str
    open_gaps: tuple[str, ...]
    snippets: tuple[EvidenceSnippet, ...]


@dataclass(frozen=True)
class ContextPolicy:
    max_units: int
    mode: str


@dataclass(frozen=True)
class ContextPacket:
    text: str
    estimated_units: int
    accessible_ids: tuple[Ref, ...]
    selected_ids: tuple[Ref, ...]
    omitted_ids: tuple[Ref, ...]
    version: str = "utf8-context-v1"


def assemble_context(actor: Actor, request: ContextRequest, policy: ContextPolicy) -> ContextPacket:
    if policy.mode not in {"concat", "engineered"} or policy.max_units <= 0:
        raise ValueError("Invalid context policy")
    for item in request.snippets:
        require_project(actor, item.ref.project_id)
        require_project(actor, item.original.project_id)
    header = json.dumps({"question": request.question, "open_gaps": request.open_gaps}, ensure_ascii=False)
    if len(header.encode()) > policy.max_units:
        raise ValueError("Context budget cannot fit the required question and gaps")
    available = tuple(dict.fromkeys(item.ref for item in request.snippets))
    relevant = {domain for gap in request.open_gaps for domain in DOMAINS.get(gap, ())}
    snippets = request.snippets
    if policy.mode == "engineered":
        snippets = tuple(sorted(snippets, key=lambda item: (item.domain not in relevant, item.source_role != "official_authority",
                                                            len(item.text.encode()), item.ref.object_id)))
    text = header
    used = []
    for snippet in snippets:
        if snippet.ref in used:
            continue
        record = "\n" + json.dumps({"id": snippet.ref.object_id, "source": snippet.domain, "data": snippet.text}, ensure_ascii=False)
        if len(text.encode()) + len(record.encode()) > policy.max_units:
            if policy.mode == "concat":
                break
            continue
        text += record
        used.append(snippet.ref)
    return ContextPacket(text, len(text.encode()), available, tuple(used), tuple(ref for ref in available if ref not in used))
