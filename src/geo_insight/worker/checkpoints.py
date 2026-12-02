from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver


@contextmanager
def open_checkpointer(path: Path, *, mutation_guard=None) -> Iterator[SqliteSaver]:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, check_same_thread=False)
    try:
        yield SqliteSaver(connection) if mutation_guard is None else _FencedCheckpointer(connection, mutation_guard)
    finally:
        connection.close()


class _FencedCheckpointer(SqliteSaver):
    def __init__(self, connection, mutation_guard) -> None:
        super().__init__(connection)
        self._mutation_guard = mutation_guard

    def put(self, config, checkpoint, metadata, new_versions):
        with self._mutation_guard():
            return super().put(config, checkpoint, metadata, new_versions)

    def put_writes(self, config, writes, task_id, task_path=""):
        with self._mutation_guard():
            return super().put_writes(config, writes, task_id, task_path)
