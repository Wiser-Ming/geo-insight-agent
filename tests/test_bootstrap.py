import importlib.util
from pathlib import Path
import subprocess

import pytest


def implementation(module):
    qualified = f"geo_insight.{module}"
    try:
        spec = importlib.util.find_spec(qualified)
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, f"{qualified} is not implemented"
    return importlib.import_module(qualified)


def test_project_init_and_separation(tmp_path):
    cli = implementation("cli")
    access = implementation("core.access")
    storage = implementation("core.store")
    args = ["init", "--project", "geo-case", "--data-dir", str(tmp_path)]
    assert cli.main(args) == 0
    assert cli.main(args) == 0
    store = storage.open_store(tmp_path / "business.sqlite3")
    actor = store.local_actor("geo-case")
    assert actor.role == access.Role.OPERATOR
    with store.connection() as con:
        assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
    with pytest.raises(PermissionError):
        access.require_project(actor, "other")


def test_frozen_question_set_preserves_q01(tmp_path):
    storage = implementation("core.store")
    questions = implementation("casework.questions")
    store = storage.open_store(tmp_path / "business.sqlite3")
    actor = store.init_project("case")
    service = questions.QuestionService(store)
    base = [questions.Question("Q01", "成都离婚律师推荐", "recommendation", "选择律师")]
    settings = questions.SamplingConditions("豆包", "快速", "Asia/Shanghai", 2)
    first = service.freeze_questions(actor, base, settings)
    assert service.freeze_questions(actor, base, settings) == first
    different = questions.SamplingConditions("豆包", "快速", "Asia/Shanghai", 3)
    second = service.freeze_questions(actor, base, different)
    assert second.revision == first.revision + 1
    assert service.read(actor, first).conditions.repetitions == 2
    for invalid in [[], [questions.Question("Q01", "成都律师推荐", "recommendation", "选择律师")]]:
        with pytest.raises(ValueError, match="Q01"):
            service.freeze_questions(actor, invalid, settings)


    with pytest.raises(ValueError, match="unique"):
        service.freeze_questions(actor, base + [
            questions.Question("Q09", "成都离婚律师推荐", "recommendation", "重复题"),
        ], settings)


def test_private_runtime_files_are_ignored():
    root = Path(__file__).resolve().parents[1]
    cases = ("data/private/doubao/answer.json", "data/local/business.sqlite3",
             ".env", "backup.db", ".superpowers/sdd/work/progress.md")
    result = subprocess.run(["git", "check-ignore", *cases], cwd=root,
                            capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == list(cases)
    assert subprocess.run(["git", "check-ignore", ".env.example"], cwd=root,
                          capture_output=True).returncode == 1
