"""SQLite 持久化存储：制度问答的长期会话记忆 + 查询审计 + 人工反馈。

为什么单独做一个 store，而不复用 sessions.py：
  - sessions.py 是内存会话（TTL 30min），保持不动以维持既有行为；
  - RAG 制度问答是新增模块，需要跨进程重启仍保留的「长期记忆」，故独立落 SQLite；
  - 短期记忆用内存 TTL，长期记忆用 SQLite，按生命周期分层。

环境变量：
  AGENT_DB_PATH  自定义库文件路径，默认 leave-agent/data/agent_state.db
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path


def _default_db_path() -> Path:
    custom = os.getenv("AGENT_DB_PATH")
    if custom:
        return Path(custom)
    return Path(__file__).resolve().parent.parent / "data" / "agent_state.db"


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


class PolicyStore:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS session_messages (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    employee_id INTEGER NOT NULL,
                    session_id  TEXT    NOT NULL,
                    role        TEXT    NOT NULL CHECK(role IN ('user','assistant')),
                    content     TEXT    NOT NULL,
                    created_at  TEXT    NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_session_key
                    ON session_messages(employee_id, session_id, id);

                CREATE TABLE IF NOT EXISTS query_logs (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id      TEXT NOT NULL,
                    employee_id   INTEGER NOT NULL,
                    session_id    TEXT NOT NULL,
                    question      TEXT NOT NULL,
                    rewritten     TEXT NOT NULL DEFAULT '',
                    intent        TEXT NOT NULL DEFAULT '',
                    top_chunks    TEXT NOT NULL DEFAULT '[]',
                    confidence    REAL NOT NULL DEFAULT 0,
                    answer        TEXT NOT NULL DEFAULT '',
                    created_at    TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_query_trace ON query_logs(trace_id);

                CREATE TABLE IF NOT EXISTS feedback (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    trace_id   TEXT NOT NULL,
                    rating     INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                    comment    TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS policy_docs (
                    doc_id     TEXT PRIMARY KEY,
                    title      TEXT NOT NULL,
                    content    TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ---------- 长期会话记忆 ----------
    def history(self, employee_id: int, session_id: str, limit: int = 12) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content FROM session_messages "
                "WHERE employee_id=? AND session_id=? ORDER BY id DESC LIMIT ?",
                (employee_id, session_id or "default", limit),
            ).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def append_message(self, employee_id: int, session_id: str, role: str, content: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO session_messages(employee_id, session_id, role, content, created_at) "
                "VALUES(?,?,?,?,?)",
                (employee_id, session_id or "default", role, content, _now()),
            )

    def clear_session(self, employee_id: int, session_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM session_messages WHERE employee_id=? AND session_id=?",
                (employee_id, session_id or "default"),
            )

    # ---------- 查询审计（供 Evals / 轨迹定位）----------
    def log_query(self, *, trace_id: str, employee_id: int, session_id: str,
                  question: str, rewritten: str, intent: str,
                  top_chunks: list[dict], confidence: float, answer: str) -> int:
        import json
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO query_logs(trace_id, employee_id, session_id, question, rewritten, "
                "intent, top_chunks, confidence, answer, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (trace_id, employee_id, session_id or "default", question, rewritten, intent,
                 json.dumps(top_chunks, ensure_ascii=False), confidence, answer, _now()),
            )
        return int(cur.lastrowid)

    def add_feedback(self, trace_id: str, rating: int, comment: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO feedback(trace_id, rating, comment, created_at) VALUES(?,?,?,?)",
                (trace_id, rating, comment, _now()),
            )

    # ---------- 知识库落库（可选：让制度文档也从 DB 加载）----------
    def upsert_doc(self, doc_id: str, title: str, content: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO policy_docs(doc_id,title,content,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(doc_id) DO UPDATE SET title=excluded.title, "
                "content=excluded.content, updated_at=excluded.updated_at",
                (doc_id, title, content, _now()),
            )

    def docs(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM policy_docs ORDER BY doc_id").fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        with self._lock, self._connect() as conn:
            queries = conn.execute("SELECT COUNT(*) AS n FROM query_logs").fetchone()["n"]
            messages = conn.execute("SELECT COUNT(*) AS n FROM session_messages").fetchone()["n"]
            avg = conn.execute("SELECT AVG(confidence) AS a FROM query_logs").fetchone()["a"]
            feedback = conn.execute("SELECT COUNT(*) AS n FROM feedback").fetchone()["n"]
        return {
            "queries": queries,
            "long_term_messages": messages,
            "avg_confidence": round(float(avg), 3) if avg else 0.0,
            "feedback": feedback,
            "db_path": str(self.db_path),
        }


policy_store = PolicyStore()
