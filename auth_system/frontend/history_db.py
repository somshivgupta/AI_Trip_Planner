"""
history_db.py — SQLite database for managing persistent chat sessions & history.
"""

import sqlite3
import os
import re
from typing import List, Dict, Optional

DB_FILE = os.getenv("CHAT_HISTORY_DB", os.path.join(os.path.dirname(__file__), "data", "chat_history.db"))


def _get_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB_FILE)), exist_ok=True)
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create the sessions and messages tables if they do not exist."""
    with _get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_sessions_user 
            ON sessions (user_id, updated_at DESC)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id) REFERENCES sessions (session_id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_messages_session 
            ON messages (session_id, id ASC)
        """)
        conn.commit()


def clean_title_from_prompt(prompt: str) -> str:
    """Generate a neat short title from the user prompt."""
    cleaned = re.sub(r'^(plan a|plan|i want to visit|trip to|itinerary for)\s+', '', prompt, flags=re.IGNORECASE).strip()
    if not cleaned:
        cleaned = prompt.strip()
    # Capitalize first letter
    cleaned = cleaned[:1].upper() + cleaned[1:] if cleaned else "New Trip"
    if len(cleaned) > 28:
        return cleaned[:25].rstrip() + "..."
    return cleaned


def get_user_sessions(user_id: str) -> List[Dict]:
    """Retrieve all chat sessions for a specific user, sorted newest first."""
    init_db()
    with _get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT session_id, user_id, title, created_at, updated_at 
            FROM sessions 
            WHERE user_id = ? 
            ORDER BY updated_at DESC
            """,
            (user_id,)
        )
        return [dict(row) for row in cursor.fetchall()]


def get_session_messages(session_id: str) -> List[Dict]:
    """Retrieve all messages in a session in chronological order."""
    init_db()
    with _get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT role, content, created_at 
            FROM messages 
            WHERE session_id = ? 
            ORDER BY id ASC
            """,
            (session_id,)
        )
        return [dict(row) for row in cursor.fetchall()]


def save_message(session_id: str, user_id: str, role: str, content: str, custom_title: Optional[str] = None):
    """
    Save a message to the database. If this is a new session, creates the session record.
    If session exists, updates its updated_at timestamp.
    """
    init_db()
    with _get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT session_id FROM sessions WHERE session_id = ?", (session_id,))
        exists = cursor.fetchone()

        if not exists:
            title = custom_title or clean_title_from_prompt(content)
            cursor.execute(
                """
                INSERT INTO sessions (session_id, user_id, title, updated_at) 
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (session_id, user_id, title)
            )
        else:
            cursor.execute(
                """
                UPDATE sessions 
                SET updated_at = CURRENT_TIMESTAMP 
                WHERE session_id = ?
                """,
                (session_id,)
            )

        cursor.execute(
            """
            INSERT INTO messages (session_id, role, content) 
            VALUES (?, ?, ?)
            """,
            (session_id, role, content)
        )
        conn.commit()


def delete_session(session_id: str):
    """Delete a session and all its messages."""
    init_db()
    with _get_connection() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        conn.commit()
