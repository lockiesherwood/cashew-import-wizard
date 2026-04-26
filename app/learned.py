"""
Persistent learned mappings for Cashew Import Wizard.

Stores user corrections as { normalized_title: category_name } in
/data/learned_mappings.json, which is mounted as a Docker volume so it
survives container rebuilds and restarts.

Each user's cashew.db has different category names, so learned mappings
are stored with the exact category name the user confirmed.
"""
import json
import os
from pathlib import Path

DATA_DIR     = Path(os.environ.get("DATA_DIR", "/data"))
LEARNED_FILE = DATA_DIR / "learned_mappings.json"


def load_learned() -> dict[str, str]:
    """
    Load all learned mappings.
    Returns a dict of { lowercased_title: category_name }.
    Returns empty dict if the file doesn't exist or can't be read.
    """
    try:
        if LEARNED_FILE.exists():
            with open(LEARNED_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {k.lower().strip(): str(v).strip() for k, v in data.items()}
    except Exception:
        pass
    return {}


def save_corrections(corrections: list[dict]) -> int:
    """
    Merge a list of { title, category } corrections into the learned file.
    - Skips entries where category is empty or 'Uncategorized'.
    - The title is lowercased and stripped before storing.
    - Returns the number of *new* entries added (not updated).
    """
    existing = load_learned()
    before   = len(existing)

    for item in corrections:
        title    = str(item.get("title", "")).lower().strip()
        category = str(item.get("category", "")).strip()
        if title and category and category != "Uncategorized":
            existing[title] = category

    after = len(existing)

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LEARNED_FILE, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2, ensure_ascii=False, sort_keys=True)
    except Exception:
        pass  # Silently skip — learned mappings are a nice-to-have

    return after - before


def get_stats() -> dict:
    """Return stats about the learned mappings file."""
    mappings = load_learned()
    return {
        "total_learned": len(mappings),
        "file_exists":   LEARNED_FILE.exists(),
    }
