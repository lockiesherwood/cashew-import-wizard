"""
Cashew Import Wizard — Flask application entry point.
"""
import csv
import io
import json
import os
import queue
import threading

from flask import Flask, Response, jsonify, render_template, request, send_file, stream_with_context

from categorizer import Categorizer
from db_reader import read_cashew_db
from learned import get_stats as learned_stats, load_learned, save_corrections
from ollama_categorizer import (
    BATCH_SIZE,
    OLLAMA_MODEL,
    categorize_uncategorized,
    is_model_available,
    is_ollama_available,
    pull_model,
)
from parsers import (
    DATE_FORMAT_PRESETS,
    KNOWN_FORMATS,
    get_suggested_mapping,
    normalize_transactions,
    parse_csv,
)

app = Flask(__name__)
app.secret_key = os.urandom(32)

# ──────────────────────────────────────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────────────────────────────────────

MAX_CSV_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_DB_BYTES  = 50 * 1024 * 1024  # 50 MB


def _error(msg: str, status: int = 400):
    return jsonify({"error": msg}), status


# ──────────────────────────────────────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/parse-csv", methods=["POST"])
def api_parse_csv():
    """
    Accepts a multipart/form-data upload with field 'csv_file'.
    Returns:
      {
        detected_format: str,           // 'ING' | 'NAB' | 'UNKNOWN'
        detected_display: str,          // human-readable bank name
        columns: [str],                 // header columns (non-empty)
        sample_rows: [{...}],           // first 5 rows
        total_rows: int,
        rows: [{...}],                  // all rows (raw)
        suggested_mapping: {...},
        date_format_presets: [...],
        known_formats: {...}
      }
    """
    f = request.files.get("csv_file")
    if not f:
        return _error("No CSV file provided.")
    if f.content_length and f.content_length > MAX_CSV_BYTES:
        return _error("CSV file too large (max 10 MB).")

    raw = f.read(MAX_CSV_BYTES)
    # Handle BOM
    content = raw.decode("utf-8-sig", errors="replace")

    try:
        detected, columns, rows = parse_csv(content)
    except Exception as exc:
        return _error(f"Failed to parse CSV: {exc}")

    if not columns:
        return _error("CSV appears to have no header row.")

    suggested = get_suggested_mapping(detected)
    display_name = KNOWN_FORMATS.get(detected, {}).get("display_name", "Unknown bank")

    return jsonify(
        {
            "detected_format":  detected,
            "detected_display": display_name,
            "columns":          columns,
            "sample_rows":      rows[:5],
            "total_rows":       len(rows),
            "rows":             rows,
            "suggested_mapping": suggested,
            "date_format_presets": DATE_FORMAT_PRESETS,
        }
    )


@app.route("/api/parse-db", methods=["POST"])
def api_parse_db():
    """
    Accepts a multipart/form-data upload with field 'db_file' (cashew.db).
    Returns:
      {
        categories: [{pk, name, is_income, is_subcategory, parent, associated_titles}]
      }
    """
    f = request.files.get("db_file")
    if not f:
        return _error("No database file provided.")

    db_bytes = f.read(MAX_DB_BYTES)
    if not db_bytes:
        return _error("Database file is empty.")

    # Quick magic bytes check for SQLite (works regardless of file extension)
    if not db_bytes.startswith(b"SQLite format 3"):
        return _error("File does not appear to be a valid SQLite database. "
                      "Make sure you are uploading the cashew.db (or .sql) file "
                      "exported from Cashew — not a plain text SQL script.")

    try:
        categories = read_cashew_db(db_bytes)
    except Exception as exc:
        return _error(f"Failed to read database: {exc}")

    return jsonify({"categories": categories})


@app.route("/api/ollama-status", methods=["GET"])
def api_ollama_status():
    """
    Returns the current state of the Ollama sidecar.
    {
      available: bool,      // Ollama process is reachable
      model_ready: bool,    // required model is already pulled
      model: str            // model name in use
    }
    """
    available   = is_ollama_available()
    model_ready = is_model_available() if available else False
    return jsonify({
        "available":   available,
        "model_ready": model_ready,
        "model":       OLLAMA_MODEL,
    })


@app.route("/api/ollama-pull", methods=["POST"])
def api_ollama_pull():
    """Trigger a model pull on the Ollama sidecar. Blocks until complete."""
    if not is_ollama_available():
        return _error("Ollama is not reachable.", 503)
    success = pull_model()
    if not success:
        return _error("Model pull failed — check Ollama logs.", 500)
    return jsonify({"ok": True, "model": OLLAMA_MODEL})


@app.route("/api/process", methods=["POST"])
def api_process():
    """
    Accepts JSON body, streams Server-Sent Events (text/event-stream).
    Event types:
      {type: "status",   message: str}
      {type: "progress", batch: int, total_batches: int, done: int, total: int, message: str}
      {type: "done",     transactions: [...], category_names: [...], ...}
      {type: "error",    error: str}
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return _error("Invalid JSON body.")

    raw_rows     = data.get("rows", [])
    mapping      = data.get("mapping", {})
    account_name = data.get("account_name", "")
    categories   = data.get("categories", [])
    use_ollama   = data.get("use_ollama", False)

    if not raw_rows:
        return _error("No rows to process.")
    if not mapping.get("date_col"):
        return _error("Mapping is incomplete: date_col is required.")

    # All request data captured above — safe to use inside the generator thread.
    def _generate():
        q: queue.Queue = queue.Queue()

        def _emit(obj: dict) -> str:
            return f"data: {json.dumps(obj)}\n\n"

        def _run():
            try:
                q.put({"type": "status", "message": f"Normalising {len(raw_rows)} rows…"})

                try:
                    transactions = normalize_transactions(raw_rows, mapping, account_name)
                except Exception as exc:
                    q.put({"type": "error", "error": f"Normalization failed: {exc}"})
                    return

                q.put({"type": "status", "message": f"Running categorization rules on {len(transactions)} transactions…"})

                learned     = load_learned()
                categorizer = Categorizer(categories, learned_mappings=learned)
                categorizer.batch_categorize(transactions)

                uncat_count  = sum(1 for tx in transactions if not tx.get("category") or tx["category"] == "Uncategorized")
                auto_count   = sum(1 for tx in transactions if tx.get("confidence", 0) > 0)
                q.put({"type": "status", "message": f"Rules done — {auto_count} categorized, {uncat_count} remaining."})

                ollama_used = False
                if use_ollama and is_ollama_available() and is_model_available():
                    total_unique = len({
                        tx.get("title", "").lower().strip()
                        for tx in transactions
                        if not tx.get("category") or tx["category"] == "Uncategorized"
                    })
                    total_batches = max(1, -(-total_unique // BATCH_SIZE))
                    q.put({
                        "type": "status",
                        "message": (
                            f"Starting AI — {uncat_count} transactions, "
                            f"{total_unique} unique titles, {total_batches} batch{'es' if total_batches != 1 else ''}…"
                        ),
                    })

                    def on_progress(batch_num, total_batches, done_unique, total_unique):
                        q.put({
                            "type":         "progress",
                            "batch":        batch_num,
                            "total_batches": total_batches,
                            "done":         done_unique,
                            "total":        total_unique,
                            "message":      f"AI batch {batch_num}/{total_batches} — {done_unique}/{total_unique} unique titles done…",
                        })

                    all_cat_names    = categorizer.get_all_category_names()
                    income_cat_names = categorizer.get_income_category_names()
                    associated_hints = categorizer._title_to_cat
                    categorize_uncategorized(
                        transactions, all_cat_names, income_cat_names, associated_hints,
                        progress_callback=on_progress,
                    )
                    ollama_used = True

                    ai_count   = sum(1 for tx in transactions if tx.get("ai_tagged"))
                    still_uncat = sum(1 for tx in transactions if not tx.get("category") or tx["category"] == "Uncategorized")
                    q.put({"type": "status", "message": f"AI done — {ai_count} categorized by AI, {still_uncat} still uncategorized."})

                stats = learned_stats()
                q.put({
                    "type":           "done",
                    "transactions":   transactions,
                    "category_names": categorizer.get_all_category_names(),
                    "builtin_remap":  categorizer._builtin_remap,
                    "ollama_used":    ollama_used,
                    "total_learned":  stats["total_learned"],
                })
            except Exception as exc:
                q.put({"type": "error", "error": str(exc)})

        t = threading.Thread(target=_run, daemon=True)
        t.start()

        while True:
            try:
                event = q.get(timeout=120)
                yield _emit(event)
                if event["type"] in ("done", "error"):
                    break
            except queue.Empty:
                yield _emit({"type": "keepalive"})

        t.join(timeout=5)

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@app.route("/api/ai-retry", methods=["POST"])
def api_ai_retry():
    """
    Re-run Ollama categorization over still-uncategorized transactions.
    Accepts: {transactions: [...], categories: [...]}
    Streams SSE identical to /api/process (progress + done events).
    The full transactions list is returned in the 'done' event so the
    frontend can merge AI results back by _idx.
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return _error("Invalid JSON body.")

    transactions = data.get("transactions", [])
    categories   = data.get("categories", [])

    if not transactions:
        return _error("No transactions provided.")

    def _generate():
        q: queue.Queue = queue.Queue()

        def _emit(obj: dict) -> str:
            return f"data: {json.dumps(obj)}\n\n"

        def _run():
            try:
                uncat_count = sum(
                    1 for tx in transactions
                    if not tx.get("category") or tx["category"] == "Uncategorized"
                )
                if uncat_count == 0:
                    q.put({"type": "status", "message": "Nothing to categorize — all transactions already have a category."})
                    q.put({"type": "done", "transactions": transactions})
                    return

                learned          = load_learned()
                categorizer      = Categorizer(categories, learned_mappings=learned)
                all_cat_names    = categorizer.get_all_category_names()
                income_cat_names = categorizer.get_income_category_names()
                associated_hints = categorizer._title_to_cat

                total_unique  = len({
                    tx.get("title", "").lower().strip()
                    for tx in transactions
                    if not tx.get("category") or tx["category"] == "Uncategorized"
                })
                total_batches = max(1, -(-total_unique // BATCH_SIZE))
                q.put({
                    "type": "status",
                    "message": (
                        f"Re-running AI on {uncat_count} transactions "
                        f"({total_unique} unique titles, {total_batches} batch{'es' if total_batches != 1 else ''})…"
                    ),
                })

                def on_progress(batch_num, total_batches, done_unique, total_unique):
                    q.put({
                        "type":          "progress",
                        "batch":         batch_num,
                        "total_batches": total_batches,
                        "done":          done_unique,
                        "total":         total_unique,
                        "message":       f"Batch {batch_num}/{total_batches} — {done_unique}/{total_unique} unique titles done…",
                    })

                categorize_uncategorized(
                    transactions, all_cat_names, income_cat_names, associated_hints,
                    progress_callback=on_progress,
                )

                ai_count    = sum(1 for tx in transactions if tx.get("ai_tagged"))
                still_uncat = sum(1 for tx in transactions if not tx.get("category") or tx["category"] == "Uncategorized")
                q.put({"type": "status", "message": f"Done — {ai_count} categorized by AI, {still_uncat} still uncategorized."})
                q.put({"type": "done", "transactions": transactions})

            except Exception as exc:
                q.put({"type": "error", "error": str(exc)})

        t = threading.Thread(target=_run, daemon=True)
        t.start()

        while True:
            try:
                event = q.get(timeout=120)
                yield _emit(event)
                if event["type"] in ("done", "error"):
                    break
            except queue.Empty:
                yield _emit({"type": "keepalive"})

        t.join(timeout=5)

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@app.route("/api/learn", methods=["POST"])
def api_learn():
    """
    Accepts JSON: { corrections: [{title, category}] }
    Saves user-confirmed title→category pairs to the persistent learned store.
    Returns: { ok: true, new_mappings: int, total_learned: int }
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return _error("Invalid JSON body.")
    corrections = data.get("corrections", [])
    new_count   = save_corrections(corrections)
    stats       = learned_stats()
    return jsonify({"ok": True, "new_mappings": new_count, "total_learned": stats["total_learned"]})


@app.route("/api/export", methods=["POST"])
def api_export():
    """
    Accepts JSON:
      {
        transactions: [{date, amount, category, title, note, account, include}]
      }
    Returns a downloadable CSV file in Cashew import format.
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return _error("Invalid JSON body.")

    transactions = data.get("transactions", [])
    # Only export rows the user has marked for inclusion
    to_export = [tx for tx in transactions if tx.get("include", True)]

    if not to_export:
        return _error("No transactions selected for export.")

    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    # Cashew import column order — must match exactly
    writer.writerow(["Date", "Amount", "Category", "Title", "Note", "Account"])

    for tx in to_export:
        writer.writerow(
            [
                tx.get("date", ""),
                tx.get("amount", ""),
                tx.get("category", ""),
                tx.get("title", ""),
                tx.get("note", ""),
                tx.get("account", ""),
            ]
        )

    csv_bytes = output.getvalue().encode("utf-8")
    return send_file(
        io.BytesIO(csv_bytes),
        mimetype="text/csv",
        as_attachment=True,
        download_name="cashew_import.csv",
    )


# ──────────────────────────────────────────────────────────────────────────────
# Dev entry point
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
