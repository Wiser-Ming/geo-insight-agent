from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import os
from tempfile import NamedTemporaryFile

from geo_insight.core.access import Actor, Ref, require_project
from geo_insight.core.store import Store


@dataclass(frozen=True)
class RawDocument:
    content: bytes
    media_type: str
    name: str | None = None


class EvidenceStore:
    def __init__(self, store: Store) -> None:
        self.root = store.path.parent / "objects"

    def put_raw(self, actor: Actor, document: RawDocument) -> Ref:
        digest = sha256(document.content).hexdigest()
        ref = Ref(actor.project_id, "raw_evidence", digest, 1)
        destination = self._path(actor, ref)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            self.read_raw(actor, ref)
            return ref
        with NamedTemporaryFile(dir=destination.parent, delete=False) as handle:
            pending = Path(handle.name)
            try:
                handle.write(document.content)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                handle.close()
                pending.unlink(missing_ok=True)
                raise
        try:
            os.replace(pending, destination)
        finally:
            pending.unlink(missing_ok=True)
        return ref

    def read_raw(self, actor: Actor, ref: Ref) -> bytes:
        content = self._path(actor, ref).read_bytes()
        if sha256(content).hexdigest() != ref.object_id:
            raise ValueError("Raw evidence hash mismatch")
        return content

    def _path(self, actor: Actor, ref: Ref) -> Path:
        require_project(actor, ref.project_id)
        if ref.kind != "raw_evidence" or ref.revision != 1 or len(ref.object_id) != 64:
            raise ValueError("Invalid raw evidence reference")
        if any(digit not in "0123456789abcdef" for digit in ref.object_id):
            raise ValueError("Invalid raw evidence digest")
        project_key = sha256(ref.project_id.encode()).hexdigest()
        return self.root / project_key / ref.object_id[:2] / ref.object_id
