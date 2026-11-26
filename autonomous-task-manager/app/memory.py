import sqlite3
import json
import os
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from app.schemas import TaskStatus, SubtaskStatus

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "autonomous_tasks.db"))

def get_db_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.executescript("""
    CREATE TABLE IF NOT EXISTS tasks (
        task_id TEXT PRIMARY KEY,
        instruction TEXT NOT NULL,
        user_id TEXT,
        context TEXT,
        approval_policy TEXT,
        status TEXT NOT NULL,
        progress INTEGER DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS subtasks (
        id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        name TEXT NOT NULL,
        action TEXT NOT NULL,
        status TEXT NOT NULL,
        priority INTEGER DEFAULT 1,
        depends_on TEXT,
        completion_condition TEXT,
        approval_required INTEGER DEFAULT 0,
        arguments TEXT,
        result TEXT,
        error TEXT,
        retry_count INTEGER DEFAULT 0,
        missing_inputs TEXT,
        PRIMARY KEY (task_id, id),
        FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        event_type TEXT NOT NULL,
        details TEXT NOT NULL,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        subtask_id TEXT NOT NULL,
        payload_hash TEXT NOT NULL,
        decision TEXT NOT NULL,
        approver TEXT,
        comment TEXT,
        timestamp TEXT NOT NULL,
        action_summary TEXT,
        result TEXT,
        FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
    );
    """)
    conn.commit()
    conn.close()

def save_task(
    task_id: str,
    instruction: str,
    user_id: str,
    context: Dict[str, Any],
    approval_policy: str,
    status: TaskStatus,
    progress: int = 0
):
    conn = get_db_connection()
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO tasks (task_id, instruction, user_id, context, approval_policy, status, progress, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(task_id) DO UPDATE SET
        status = excluded.status,
        progress = excluded.progress,
        updated_at = excluded.updated_at
    """, (
        task_id,
        instruction,
        user_id,
        json.dumps(context),
        approval_policy,
        status.value,
        progress,
        now,
        now
    ))
    conn.commit()
    conn.close()

def update_task_status(task_id: str, status: TaskStatus, progress: Optional[int] = None):
    conn = get_db_connection()
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()
    if progress is not None:
        cursor.execute(
            "UPDATE tasks SET status = ?, progress = ?, updated_at = ? WHERE task_id = ?",
            (status.value, progress, now, task_id)
        )
    else:
        cursor.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE task_id = ?",
            (status.value, now, task_id)
        )
    conn.commit()
    conn.close()

def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        return None
    data = dict(row)
    data["context"] = json.loads(data["context"]) if data.get("context") else {}
    return data

def save_subtasks(task_id: str, subtasks: List[Dict[str, Any]]):
    conn = get_db_connection()
    cursor = conn.cursor()
    for st in subtasks:
        cursor.execute("""
        INSERT INTO subtasks (
            id, task_id, name, action, status, priority, depends_on,
            completion_condition, approval_required, arguments, result, error, retry_count, missing_inputs
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(task_id, id) DO UPDATE SET
            status = excluded.status,
            arguments = excluded.arguments,
            result = excluded.result,
            error = excluded.error,
            retry_count = excluded.retry_count,
            missing_inputs = excluded.missing_inputs
        """, (
            st["id"],
            task_id,
            st["name"],
            st["action"],
            st["status"] if isinstance(st["status"], str) else st["status"].value,
            st.get("priority", 1),
            json.dumps(st.get("depends_on", [])),
            st.get("completion_condition", ""),
            1 if st.get("approval_required") else 0,
            json.dumps(st.get("arguments", {})),
            json.dumps(st.get("result")) if st.get("result") is not None else None,
            st.get("error"),
            st.get("retry_count", 0),
            json.dumps(st.get("missing_inputs", []))
        ))
    conn.commit()
    conn.close()

def update_subtask(task_id: str, subtask_id: str, updates: Dict[str, Any]):
    conn = get_db_connection()
    cursor = conn.cursor()
    fields = []
    values = []
    for k, v in updates.items():
        if k in ("depends_on", "arguments", "missing_inputs"):
            fields.append(f"{k} = ?")
            values.append(json.dumps(v))
        elif k == "result":
            fields.append(f"{k} = ?")
            values.append(json.dumps(v) if v is not None else None)
        elif k == "status":
            fields.append(f"{k} = ?")
            values.append(v if isinstance(v, str) else v.value)
        elif k == "approval_required":
            fields.append(f"{k} = ?")
            values.append(1 if v else 0)
        else:
            fields.append(f"{k} = ?")
            values.append(v)
    values.extend([task_id, subtask_id])
    query = f"UPDATE subtasks SET {', '.join(fields)} WHERE task_id = ? AND id = ?"
    cursor.execute(query, values)
    conn.commit()
    conn.close()

def get_subtasks(task_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM subtasks WHERE task_id = ? ORDER BY priority ASC, id ASC", (task_id,))
    rows = cursor.fetchall()
    conn.close()
    result = []
    for r in rows:
        item = dict(r)
        item["depends_on"] = json.loads(item["depends_on"]) if item.get("depends_on") else []
        item["arguments"] = json.loads(item["arguments"]) if item.get("arguments") else {}
        item["result"] = json.loads(item["result"]) if item.get("result") is not None else None
        item["missing_inputs"] = json.loads(item["missing_inputs"]) if item.get("missing_inputs") else []
        item["approval_required"] = bool(item.get("approval_required"))
        result.append(item)
    return result

def add_audit_event(task_id: str, event_type: str, details: Dict[str, Any]):
    conn = get_db_connection()
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO audit_events (task_id, timestamp, event_type, details)
    VALUES (?, ?, ?, ?)
    """, (task_id, now, event_type, json.dumps(details)))
    conn.commit()
    conn.close()

def get_audit_events(task_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM audit_events WHERE task_id = ? ORDER BY id ASC", (task_id,))
    rows = cursor.fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["details"] = json.loads(d["details"]) if d.get("details") else {}
        out.append(d)
    return out

def record_approval(
    task_id: str,
    subtask_id: str,
    payload_hash: str,
    decision: str,
    approver: str,
    comment: str,
    action_summary: str,
    result: Optional[str] = None
):
    conn = get_db_connection()
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()
    cursor.execute("""
    INSERT INTO approvals (task_id, subtask_id, payload_hash, decision, approver, comment, timestamp, action_summary, result)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (task_id, subtask_id, payload_hash, decision, approver, comment, now, action_summary, result))
    conn.commit()
    conn.close()

def get_approval(task_id: str, subtask_id: str) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT * FROM approvals WHERE task_id = ? AND subtask_id = ? ORDER BY id DESC LIMIT 1",
        (task_id, subtask_id)
    )
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return None

def clear_demo_data():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM approvals")
    cursor.execute("DELETE FROM audit_events")
    cursor.execute("DELETE FROM subtasks")
    cursor.execute("DELETE FROM tasks")
    conn.commit()
    conn.close()

# Auto-initialize database on import
init_db()
