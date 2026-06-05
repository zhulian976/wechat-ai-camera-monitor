import sqlite3
import uuid
import json
from datetime import datetime
from contextlib import contextmanager

from config import DB_PATH

@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                task_id       TEXT PRIMARY KEY,
                user_id       TEXT NOT NULL,
                channel_id    TEXT NOT NULL,
                camera_id     TEXT NOT NULL,
                event_desc    TEXT NOT NULL,
                event_type    TEXT NOT NULL,
                gemini_prompt TEXT NOT NULL,
                frame_count   INTEGER NOT NULL DEFAULT 2,
                threshold     REAL NOT NULL,
                status        TEXT NOT NULL DEFAULT 'running',
                created_at    TEXT NOT NULL,
                last_checked  TEXT,
                last_forced   TEXT,
                fail_count    INTEGER NOT NULL DEFAULT 0,
                last_retry    TEXT,
                retry_count   INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notify_log (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id    TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                message    TEXT NOT NULL,
                sent_at    TEXT NOT NULL
            )
        """)

def create_task(channel_id, user_id, camera_id, event_desc,
                event_type, gemini_prompt, frame_count, threshold):
    task_id = str(uuid.uuid4())[:8]
    now = datetime.now().isoformat()
    with get_db() as conn:
        conn.execute("""
            INSERT INTO tasks
            (task_id, user_id, channel_id, camera_id, event_desc,
             event_type, gemini_prompt, frame_count, threshold,
             status, created_at, last_forced)
            VALUES (?,?,?,?,?,?,?,?,?,'running',?,?)
        """, (task_id, user_id, channel_id, camera_id, event_desc,
              event_type, gemini_prompt, frame_count, threshold, now, now))
    return task_id

def get_running_tasks():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='running'"
        ).fetchall()
    return [dict(r) for r in rows]

def get_offline_tasks():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status='offline'"
        ).fetchall()
    return [dict(r) for r in rows]

def get_user_tasks(channel_id):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE channel_id=? AND status='running'",
            (channel_id,)
        ).fetchall()
    return [dict(r) for r in rows]

def update_task_status(task_id, status):
    with get_db() as conn:
        conn.execute(
            "UPDATE tasks SET status=? WHERE task_id=?",
            (status, task_id)
        )

def update_task_checked(task_id, last_checked=None, last_forced=None,
                         fail_count=None, retry_count=None, last_retry=None):
    now = datetime.now().isoformat()
    with get_db() as conn:
        if last_forced:
            conn.execute(
                "UPDATE tasks SET last_checked=?, last_forced=?, fail_count=0 WHERE task_id=?",
                (now, now, task_id)
            )
        elif fail_count is not None:
            conn.execute(
                "UPDATE tasks SET fail_count=? WHERE task_id=?",
                (fail_count, task_id)
            )
        elif retry_count is not None:
            conn.execute(
                "UPDATE tasks SET retry_count=?, last_retry=?, status='running', fail_count=0 WHERE task_id=?",
                (retry_count, now, task_id)
            )
        else:
            conn.execute(
                "UPDATE tasks SET last_checked=? WHERE task_id=?",
                (now, task_id)
            )

def stop_task_by_camera(channel_id, camera_id):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT task_id FROM tasks WHERE camera_id=? AND status='running'",
            (camera_id,)
        ).fetchall()
        if rows:
            task_ids = [r["task_id"] for r in rows]
            placeholders = ",".join("?" * len(task_ids))
            conn.execute(
                f"UPDATE tasks SET status='cancelled' WHERE task_id IN ({placeholders})",
                task_ids
            )
    return [r["task_id"] for r in rows]

def stop_all_user_tasks(channel_id):
    with get_db() as conn:
        conn.execute(
            "UPDATE tasks SET status='cancelled' WHERE status IN ('running','offline')"
        )
