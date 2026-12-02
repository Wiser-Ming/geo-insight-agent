from datetime import datetime, timezone
import json
import sqlite3

import pytest

from geo_insight.core.store import open_store


def test_backup_restores_databases_and_rejects_modified_bundle(tmp_path):
    from geo_insight.worker.backup import create_bundle, restore_bundle

    store = open_store(tmp_path / "source" / "business.sqlite3")
    store.init_project("case")
    with sqlite3.connect(store.path.parent / "workbench-checkpoints.sqlite3") as con:
        con.execute("CREATE TABLE checkpoints (id TEXT)")
        con.execute("INSERT INTO checkpoints VALUES ('saved')")
    bundle = tmp_path / "backup"
    restored = tmp_path / "restored"
    now = datetime.now(timezone.utc)
    manifest = create_bundle(store, "case", bundle, now)
    assert manifest["state"]["business.sqlite3"]["projects"]["rows"] == 1
    assert restore_bundle(bundle, restored) == manifest
    with sqlite3.connect(restored / "workbench-checkpoints.sqlite3") as con:
        assert con.execute("SELECT id FROM checkpoints").fetchone()[0] == "saved"
    (bundle / "business.sqlite3").write_bytes(b"changed")
    with pytest.raises(ValueError, match="integrity"):
        restore_bundle(bundle, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
    assert json.loads((bundle / "manifest.json").read_text())["project"] == "case"
