"""Pendências do assistente e histórico da conversa, no mesmo SQLite da carteira."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from storage.db import get_connection

_SCHEMA = """
CREATE TABLE IF NOT EXISTS assistant_actions (
    id TEXT PRIMARY KEY,
    portfolio_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assistant_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assistant_actions_portfolio
    ON assistant_actions(portfolio_id, status);
CREATE INDEX IF NOT EXISTS idx_assistant_messages_portfolio
    ON assistant_messages(portfolio_id, id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _conn(db_path=None):
    conn = get_connection(db_path)
    conn.executescript(_SCHEMA)
    return conn


def create_action(portfolio_id: int, kind: str, summary: str, payload: dict, db_path=None) -> dict:
    action_id = uuid.uuid4().hex
    created = _now()
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO assistant_actions
            (id, portfolio_id, kind, summary, payload, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            (action_id, int(portfolio_id), kind, summary, json.dumps(payload, ensure_ascii=False), created),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "id": action_id,
        "portfolio_id": int(portfolio_id),
        "kind": kind,
        "summary": summary,
        "payload": payload,
        "status": "pending",
        "created_at": created,
    }


def list_actions(portfolio_id: int, *, status: str | None = "pending", db_path=None) -> list[dict]:
    conn = _conn(db_path)
    try:
        if status:
            rows = conn.execute(
                """
                SELECT id, portfolio_id, kind, summary, payload, status, created_at
                FROM assistant_actions
                WHERE portfolio_id = ? AND status = ?
                ORDER BY created_at DESC
                """,
                (int(portfolio_id), status),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, portfolio_id, kind, summary, payload, status, created_at
                FROM assistant_actions
                WHERE portfolio_id = ?
                ORDER BY created_at DESC
                """,
                (int(portfolio_id),),
            ).fetchall()
    finally:
        conn.close()
    return [_action_row(row) for row in rows]


def get_action(portfolio_id: int, action_id: str, db_path=None) -> dict | None:
    conn = _conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, portfolio_id, kind, summary, payload, status, created_at
            FROM assistant_actions
            WHERE portfolio_id = ? AND id = ?
            """,
            (int(portfolio_id), action_id),
        ).fetchone()
    finally:
        conn.close()
    return _action_row(row) if row else None


def delete_action(portfolio_id: int, action_id: str, db_path=None) -> bool:
    conn = _conn(db_path)
    try:
        cur = conn.execute(
            "DELETE FROM assistant_actions WHERE portfolio_id = ? AND id = ? AND status = 'pending'",
            (int(portfolio_id), action_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_action(portfolio_id: int, action_id: str, status: str, db_path=None) -> None:
    conn = _conn(db_path)
    try:
        conn.execute(
            "UPDATE assistant_actions SET status = ? WHERE portfolio_id = ? AND id = ?",
            (status, int(portfolio_id), action_id),
        )
        conn.commit()
    finally:
        conn.close()


def add_message(portfolio_id: int, role: str, content: str, db_path=None) -> None:
    conn = _conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO assistant_messages (portfolio_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (int(portfolio_id), role, content, _now()),
        )
        conn.execute(
            """
            DELETE FROM assistant_messages
            WHERE portfolio_id = ? AND id NOT IN (
                SELECT id FROM assistant_messages
                WHERE portfolio_id = ?
                ORDER BY id DESC
                LIMIT 16
            )
            """,
            (int(portfolio_id), int(portfolio_id)),
        )
        conn.commit()
    finally:
        conn.close()


def list_messages(portfolio_id: int, db_path=None) -> list[dict]:
    conn = _conn(db_path)
    try:
        rows = conn.execute(
            """
            SELECT role, content, created_at
            FROM assistant_messages
            WHERE portfolio_id = ?
            ORDER BY id ASC
            """,
            (int(portfolio_id),),
        ).fetchall()
    finally:
        conn.close()
    return [{"role": row[0], "content": row[1], "created_at": row[2]} for row in rows]


def clear_messages(portfolio_id: int, db_path=None) -> None:
    conn = _conn(db_path)
    try:
        conn.execute("DELETE FROM assistant_messages WHERE portfolio_id = ?", (int(portfolio_id),))
        conn.commit()
    finally:
        conn.close()


def _action_row(row) -> dict:
    return {
        "id": row[0],
        "portfolio_id": row[1],
        "kind": row[2],
        "summary": row[3],
        "payload": json.loads(row[4]),
        "status": row[5],
        "created_at": row[6],
    }
