"""
Reads a Cashew SQLite database (cashew.db) from raw bytes and extracts
the categories taxonomy and associated merchant titles used for categorization.
"""
import os
import sqlite3
import tempfile


def read_cashew_db(db_bytes: bytes) -> list[dict]:
    """
    Parse a cashew.db file (provided as raw bytes) and return a list of
    category dicts, each with their associated merchant title strings.

    Returns:
        [
          {
            "pk":                str,
            "name":              str,
            "is_income":         bool,
            "is_subcategory":    bool,
            "parent":            str,   # parent category name, or ""
            "associated_titles": [str]  # merchant/title keywords linked in the app
          },
          ...
        ]
    """
    # Write bytes to a temp file — sqlite3 module requires a file path
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    try:
        tmp.write(db_bytes)
        tmp.flush()
        tmp.close()

        conn = sqlite3.connect(tmp.path if hasattr(tmp, "path") else tmp.name)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        # ── Fetch categories ──────────────────────────────────────────
        cur.execute(
            """
            SELECT category_pk, name, income, main_category_pk
            FROM categories
            ORDER BY "order" ASC
            """
        )
        cats = [dict(row) for row in cur.fetchall()]

        # Build pk → name lookup for parent resolution
        pk_to_name: dict[str, str] = {c["category_pk"]: c["name"] for c in cats}

        # ── Fetch associated_titles (merchant keyword mappings) ────────
        try:
            cur.execute(
                """
                SELECT category_fk, title
                FROM associated_titles
                ORDER BY "order" ASC
                """
            )
            title_rows = cur.fetchall()
        except sqlite3.OperationalError:
            # Table might not exist in older Cashew versions
            title_rows = []

        conn.close()

        # Group titles by category FK
        title_map: dict[str, list[str]] = {}
        for row in title_rows:
            fk = row["category_fk"]
            title_map.setdefault(fk, []).append(row["title"])

        # ── Assemble result ───────────────────────────────────────────
        result = []
        for cat in cats:
            pk = cat["category_pk"]
            parent_pk = cat.get("main_category_pk")
            result.append(
                {
                    "pk":                pk,
                    "name":              cat["name"],
                    "is_income":         bool(cat["income"]),
                    "is_subcategory":    parent_pk is not None,
                    "parent":            pk_to_name.get(parent_pk, "") if parent_pk else "",
                    "associated_titles": title_map.get(pk, []),
                }
            )

        return result

    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
