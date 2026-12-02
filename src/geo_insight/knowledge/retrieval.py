from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
from html import unescape
import json
import re
from urllib.parse import urlsplit

from geo_insight.core.access import Actor, Ref, Role, require_project, require_role
from geo_insight.core.store import Store
from geo_insight.evidence.lineage import LineageService
from geo_insight.evidence.store import EvidenceStore


DOMAINS = {
    "legal_authority": ("legal",), "source_quality": ("legal", "source"), "channel_access": ("channel", "source"),
    "brand_identity": ("brand",), "geo_method": ("geo",),
}
ALIASES = {"抚养权": "抚养 子女 直接抚养", "离婚财产": "夫妻 共同财产 财产分割", "用完即停": "免费额度 费用"}


@dataclass(frozen=True)
class EvidenceQuery:
    gap: str
    question: str
    region: str
    as_of: date
    limit: int = 6


@dataclass(frozen=True)
class EvidenceSnippet:
    ref: Ref
    original: Ref
    domain: str
    text: str
    start: int
    end: int
    source_role: str
    region: str
    valid_from: str
    valid_until: str | None


@dataclass(frozen=True)
class RetrievalResult:
    state: str
    domains: tuple[str, ...]
    original_question: str
    search_query: str
    snippets: tuple[EvidenceSnippet, ...]
    excluded: tuple[Ref, ...] = ()


def _terms(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]{2,}", text.lower()))
    for segment in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(segment[i:i + 2] for i in range(len(segment) - 1))
    return words


class KnowledgeIndex:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.evidence = EvidenceStore(store)
        self.lineage = LineageService(store)

    def register(self, actor: Actor, original: Ref, domain: str, text: str, region: str, *, valid_from: date,
                 valid_until: date | None = None, start: int | None = None, source_role: str = "reviewed_public") -> Ref:
        require_role(actor, Role.OPERATOR, Role.REVIEWER)
        if domain not in {entry for allowed in DOMAINS.values() for entry in allowed}:
            raise ValueError("Unknown knowledge domain")
        if (not text.strip() or len(text.encode()) > 8192 or not region or (valid_until and valid_until < valid_from)
            or source_role not in {"official_authority", "reviewed_public", "project_method"}):
            raise ValueError("Invalid knowledge evidence")
        self.lineage.trace(actor, original, "sources")
        if source_role == "official_authority":
            with self.store.connection() as con:
                pages = con.execute("SELECT final_url FROM public_source_reads WHERE project_id=? AND raw_digest=?",
                                    (actor.project_id, original.object_id)).fetchall()
            if not any((urlsplit(row["final_url"]).hostname or "").endswith((".gov.cn", ".court.gov.cn")) for row in pages):
                raise ValueError("Official authority needs an archived official government or court page")
        page = unescape(self.evidence.read_raw(actor, original).decode("utf-8", errors="replace"))
        position = page.find(text) if start is None else start
        if position < 0 or not page.startswith(text, position):
            raise ValueError("Knowledge anchor must match archived text")
        if start is None and page.find(text, position + 1) >= 0:
            raise ValueError("Repeated evidence text requires an explicit anchor")
        payload = {"original": asdict(original), "start": position, "end": position + len(text),
                   "digest": sha256(text.encode()).hexdigest(), "text": text, "source_role": source_role}
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        expires = valid_until.isoformat() if valid_until else None
        identity = json.dumps([domain, region, valid_from.isoformat(), expires, serialized], ensure_ascii=False)
        ref = Ref(actor.project_id, "knowledge_snippet", sha256(identity.encode()).hexdigest(), 1)
        with self.store.transaction() as con:
            con.execute("INSERT INTO knowledge_snippets VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (actor.project_id, ref.object_id, domain, region, valid_from.isoformat(), expires, serialized))
            self.lineage.add_edge(con, actor, ref, original, "derived_from")
        return ref

    def load_anchor(self, actor: Actor, ref: Ref) -> EvidenceSnippet:
        require_project(actor, ref.project_id)
        if ref.kind != "knowledge_snippet" or ref.revision != 1:
            raise LookupError("Expected a knowledge evidence anchor")
        with self.store.connection() as con:
            row = con.execute("SELECT * FROM knowledge_snippets WHERE project_id=? AND snippet_id=?",
                              (actor.project_id, ref.object_id)).fetchone()
        if row is None:
            raise LookupError("Knowledge anchor unavailable")
        payload = json.loads(row["payload"])
        original = Ref(**payload["original"])
        raw = unescape(self.evidence.read_raw(actor, original).decode("utf-8", errors="replace"))
        text = raw[payload["start"]:payload["end"]]
        if sha256(text.encode()).hexdigest() != payload["digest"]:
            raise ValueError("Knowledge evidence hash mismatch")
        return EvidenceSnippet(ref, original, row["domain"], text, payload["start"], payload["end"], payload["source_role"],
                               row["region"], row["valid_from"], row["valid_until"])

    def retrieve(self, actor: Actor, query: EvidenceQuery) -> RetrievalResult:
        domains = DOMAINS.get(query.gap)
        if not domains or not 1 <= query.limit <= 24 or not 0 < len(query.question) <= 1000:
            raise ValueError("Invalid retrieval scope or query")
        search = " ".join([query.question, *(rewrite for term, rewrite in ALIASES.items() if term in query.question)])
        keywords = _terms(search)
        with self.store.connection() as con:
            rows = con.execute("SELECT * FROM knowledge_snippets WHERE project_id=? ORDER BY snippet_id",
                               (actor.project_id,)).fetchall()
        matched = []
        excluded = []
        when = query.as_of.isoformat()
        for row in rows:
            if row["domain"] not in domains:
                continue
            ref = Ref(actor.project_id, "knowledge_snippet", row["snippet_id"], 1)
            if row["region"] not in {query.region, "global"} or row["valid_from"] > when or (row["valid_until"] and row["valid_until"] < when):
                excluded.append(ref)
                continue
            overlap = len(keywords & _terms(json.loads(row["payload"])["text"]))
            if overlap:
                matched.append((-overlap, ref.object_id, ref))
        snippets = tuple(self.load_anchor(actor, ref) for _, _, ref in sorted(matched)[:query.limit])
        return RetrievalResult("matched" if snippets else "no_match", domains, query.question, search, snippets, tuple(excluded))
