"""
Persistent learned mappings for Cashew Import Wizard.

Stores user corrections in /data/learned_mappings.db (SQLite database)
which is mounted as a Docker volume so it survives container rebuilds
and restarts.

Each user's cashew.db has different category names, so learned mappings
are stored with the exact category name the user confirmed.
"""
import os
import sqlite3
from pathlib import Path

DATA_DIR     = Path(os.environ.get("DATA_DIR", "/data"))
LEARNED_DB   = DATA_DIR / "learned_mappings.db"


def _get_connection():
    """Get a connection to the learned mappings database."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(LEARNED_DB)
    conn.row_factory = sqlite3.Row
    return conn


def _init_db():
    """Initialize the database schema if it doesn't exist."""
    try:
        conn = _get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS learned_mappings (
                title TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        conn.close()
    except Exception:
        pass


def load_learned() -> dict[str, str]:
    """
    Load all learned mappings from the database.
    Returns a dict of { lowercased_title: category_name }.
    Returns empty dict if the database doesn't exist or can't be read.
    """
    try:
        _init_db()
        conn = _get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT title, category FROM learned_mappings")
        mappings = {row["title"].lower().strip(): row["category"].strip() 
                   for row in cursor.fetchall()}
        conn.close()
        return mappings
    except Exception:
        return {}


def save_corrections(corrections: list[dict]) -> int:
    """
    Merge a list of { title, category } corrections into the learned database.
    - Skips entries where category is empty or 'Uncategorized'.
    - The title is lowercased and stripped before storing.
    - Returns the number of *new* entries added (not updated).
    """
    try:
        _init_db()
        existing = load_learned()
        before = len(existing)
        
        conn = _get_connection()
        cursor = conn.cursor()
        
        for item in corrections:
            title = str(item.get("title", "")).lower().strip()
            category = str(item.get("category", "")).strip()
            if title and category and category != "Uncategorized":
                cursor.execute("""
                    INSERT INTO learned_mappings (title, category, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(title) DO UPDATE SET 
                        category = excluded.category,
                        updated_at = CURRENT_TIMESTAMP
                """, (title, category))
        
        conn.commit()
        
        # Get count after to calculate new entries
        cursor.execute("SELECT COUNT(*) as count FROM learned_mappings")
        after = cursor.fetchone()["count"]
        
        conn.close()
        return after - before
    except Exception:
        return 0  # Silently skip — learned mappings are a nice-to-have


def get_stats() -> dict:
    """Return stats about the learned mappings database."""
    try:
        _init_db()
        conn = _get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM learned_mappings")
        count = cursor.fetchone()["count"]
        conn.close()
        return {
            "total_learned": count,
            "file_exists": LEARNED_DB.exists(),
        }
    except Exception:
        return {
            "total_learned": 0,
            "file_exists": False,
        }
