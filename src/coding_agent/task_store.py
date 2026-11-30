"""Persist a small local task queue, its stage events, and completed results."""

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

TERMINAL_STATUSES = {"succeeded", "review_pending", "failed", "interrupted"}
TASK_ID = re.compile(r"tsk_[0-9a-f]{32}\Z")


def now() -> str:
    return datetime.now(UTC).isoformat()


class QueueFull(RuntimeError):
    pass


class TaskStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "tasks.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, case_id TEXT NOT NULL, mode TEXT NOT NULL,
                    image TEXT NOT NULL, status TEXT NOT NULL, stage TEXT NOT NULL,
                    attempt INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
                    error_code TEXT, error_message TEXT, result_json TEXT
                );
                CREATE INDEX IF NOT EXISTS task_queue ON tasks(status, created_at);
                CREATE TABLE IF NOT EXISTS task_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
                    stage TEXT NOT NULL, event TEXT NOT NULL, attempt INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS task_event_lookup ON task_events(task_id, sequence);
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, case_id: str, mode: str, image: str, *, limit: int = 32) -> dict:
        task_id, timestamp = "tsk_" + uuid4().hex, now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT count(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0]
            if count >= limit:
                raise QueueFull("任务队列已满，请稍后提交。")
            db.execute("""INSERT INTO tasks
                (task_id, case_id, mode, image, status, stage, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', 'queued', ?, ?)""",
                       (task_id, case_id, mode, image, timestamp, timestamp))
            db.execute("""INSERT INTO task_events(task_id, stage, event, attempt, created_at)
                VALUES (?, 'queued', 'created', 0, ?)""", (task_id, timestamp))
            row = dict(db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone())
        return row

    def get(self, task_id: str) -> dict | None:
        if not TASK_ID.fullmatch(task_id):
            return None
        with self.connection() as db:
            row = db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            return dict(row) if row else None

    def events(self, task_id: str) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute("""SELECT stage, event, attempt, created_at
                FROM task_events WHERE task_id=? ORDER BY sequence""", (task_id,))]

    def claim(self, *, allow_model: bool = True) -> dict | None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tasks WHERE status='running'").fetchone():
                return None
            row = db.execute("""SELECT * FROM tasks WHERE status='queued'
                AND (? OR mode='smoke') ORDER BY created_at, task_id LIMIT 1""", (allow_model,)).fetchone()
            if row is None:
                return None
            timestamp = now()
            db.execute("""UPDATE tasks SET status='running', stage='prepare', started_at=?,
                updated_at=? WHERE task_id=? AND status='queued'""", (timestamp, timestamp, row["task_id"]))
            return dict(db.execute("SELECT * FROM tasks WHERE task_id=?", (row["task_id"],)).fetchone())

    def progress(self, task_id: str, stage: str, event: str, attempt: int):
        timestamp = now()
        with self.connection() as db:
            changed = db.execute("""UPDATE tasks SET stage=?, attempt=?, updated_at=?
                WHERE task_id=? AND status='running'""", (stage, attempt, timestamp, task_id)).rowcount
            if changed:
                db.execute("""INSERT INTO task_events(task_id, stage, event, attempt, created_at)
                    VALUES (?, ?, ?, ?, ?)""", (task_id, stage, event, attempt, timestamp))

    def finish(self, task_id: str, status: str, *, result: dict | None = None,
               error_code: str | None = None, error_message: str | None = None):
        if status not in TERMINAL_STATUSES:
            raise ValueError("A finished task must have a terminal status")
        timestamp = now()
        with self.connection() as db:
            changed = db.execute("""UPDATE tasks SET status=?, stage='done', updated_at=?,
                finished_at=?, result_json=?, error_code=?, error_message=?
                WHERE task_id=? AND status='running'""",
                                 (status, timestamp, timestamp,
                                  json.dumps(result, ensure_ascii=False) if result is not None else None,
                                  error_code, error_message, task_id)).rowcount
            if changed:
                db.execute("""INSERT INTO task_events(task_id, stage, event, attempt, created_at)
                    SELECT task_id, 'done', ?, attempt, ? FROM tasks WHERE task_id=?""",
                           (status, timestamp, task_id))

    def recover_interrupted(self):
        # Called only while holding the queue's process lock. Live job children inherit that lock.
        with self.connection() as db:
            ids = [row[0] for row in db.execute("SELECT task_id FROM tasks WHERE status='running'")]
        for task_id in ids:
            self.finish(task_id, "interrupted", error_code="worker_lost",
                        error_message="上次执行已中断，未自动重跑；已保存的运行文件仍保留。")

    def directory(self, task_id: str) -> Path:
        if not TASK_ID.fullmatch(task_id):
            raise ValueError("Invalid task ID")
        return self.root / "tasks" / task_id
