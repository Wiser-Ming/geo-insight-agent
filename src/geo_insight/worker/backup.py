from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from geo_insight.core.access import Ref
from geo_insight.core.store import Store
from geo_insight.evidence.store import EvidenceStore
from geo_insight.worker.leases import timestamp
from geo_insight.worker.recovery import backup_manifest


DATABASES = ("business.sqlite3", "workbench-checkpoints.sqlite3", "fixture-checkpoints.sqlite3",
             "collection-checkpoints.sqlite3", "collection-research-checkpoints.sqlite3")
RAW_REFS = """
SELECT raw_digest FROM observations
UNION SELECT value FROM observations, json_each(attachment_digests)
UNION SELECT raw_digest FROM reference_revisions
UNION SELECT raw_digest FROM public_source_reads
UNION SELECT parent_id FROM lineage_edges WHERE parent_kind='raw_evidence'
UNION SELECT child_id FROM lineage_edges WHERE child_kind='raw_evidence'
"""


def _open_readonly(path: Path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True))


def _copy_database(source: Path, destination: Path) -> None:
    with _open_readonly(source) as incoming, closing(sqlite3.connect(destination)) as outgoing:
        incoming.backup(outgoing)
        outgoing.execute("PRAGMA journal_mode=DELETE")


def _state(root: Path) -> dict:
    snapshot = {}
    for name in DATABASES:
        if not (root / name).is_file():
            continue
        with _open_readonly(root / name) as con:
            if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite bundle integrity check failed")
            if con.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("SQLite bundle has broken references")
            tables = con.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
            snapshot[name] = {}
            for (table,) in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                records = con.execute(f"SELECT * FROM {quoted}")
                fingerprints = sorted(sha256(repr(tuple(row)).encode()).digest() for row in records)
                snapshot[name][table] = {"rows": len(fingerprints),
                                         "records_sha256": sha256(b"".join(fingerprints)).hexdigest()}
    return snapshot


def create_bundle(store: Store, project: str, destination: Path, now: datetime) -> dict:
    actor = store.local_actor(project)
    source = store.path.parent.resolve(strict=True)
    destination = destination.resolve()
    if store.path.name != DATABASES[0] or destination == source or (source / "objects") in destination.parents:
        raise ValueError("Use a separate backup directory outside the evidence tree")
    if destination.exists():
        raise FileExistsError("Backup destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as staging:
        root = Path(staging) / "bundle"
        root.mkdir()
        with store.transaction() as con:
            if con.execute("SELECT COUNT(*) FROM projects").fetchone()[0] != 1:
                raise PermissionError("The private bundle requires a single-project database")
            if con.execute("SELECT 1 FROM worker_queue WHERE lease_until > ? LIMIT 1", (timestamp(now),)).fetchone():
                raise ValueError("Pause the local worker and wait for its current lease before backup")
            if con.execute("SELECT 1 FROM collection_runs WHERE lease_until > ? LIMIT 1", (timestamp(now),)).fetchone():
                raise ValueError("Pause browser collection and wait for its current lease before backup")
            for name in DATABASES:
                if (source / name).is_file():
                    _copy_database(source / name, root / name)
            evidence = EvidenceStore(store)
            refs = RAW_REFS
            for table in ('search_receipts', 'knowledge_run_bundles', 'business_search_receipts'):
                if con.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'", (table,)).fetchone():
                    refs += ' UNION SELECT raw_digest FROM ' + table
            for (digest,) in con.execute(refs):
                ref = Ref(project, "raw_evidence", digest, 1)
                content = evidence.read_raw(actor, ref)
                location = root / "objects" / sha256(project.encode()).hexdigest() / digest[:2] / digest
                location.parent.mkdir(parents=True, exist_ok=True)
                location.write_bytes(content)
        manifest = {"version": 1, "project": project, "files": backup_manifest(root), "state": _state(root)}
        (root / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        root.rename(destination)
    return manifest


def restore_bundle(bundle: Path, destination: Path) -> dict:
    bundle = bundle.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(bundle):
        raise ValueError("Restore requires a new independent directory")
    manifest_path = bundle / "manifest.json"
    if any(path.is_symlink() for path in bundle.rglob("*")):
        raise ValueError("Bundle integrity requires regular files and directories")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = backup_manifest(bundle)
    actual.pop("manifest.json")
    if manifest["version"] != 1 or DATABASES[0] not in actual or actual != manifest["files"]:
        raise ValueError("Bundle integrity does not match the frozen manifest")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as staging:
        root = Path(staging) / "restored"
        root.mkdir()
        for key in actual:
            target = root / key
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundle / key, target)
        if backup_manifest(root) != actual or _state(root) != manifest["state"]:
            raise ValueError("Restored files or records failed integrity verification")
        root.rename(destination)
    return manifest
