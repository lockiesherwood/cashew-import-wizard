"""
Ollama-powered Stage 4 categorizer for Cashew Import Wizard.

Only called for transactions still 'Uncategorized' after stages 0-3.
Improvements over v1:
  - Deduplicates identical titles before sending to LLM (saves round-trips)
  - Includes transaction amount sign (+/-) as an income/expense hint
  - Tells the model which categories are income-type vs expense-type
  - Tighter system prompt with JSON-only enforcement
"""
import json
import os
import re
import sys

# Lazy import — ollama package is optional (app still works without Ollama running)
try:
    import ollama as _ollama_lib
    _OLLAMA_AVAILABLE = True
except ImportError:
    _ollama_lib = None
    _OLLAMA_AVAILABLE = False

# Default model — small, fast, CPU-friendly. User can override via env var.
DEFAULT_MODEL = "llama3.2:3b"
OLLAMA_HOST   = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL  = os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)
AI_CONFIDENCE = 91  # Confidence value assigned to all LLM hits

# How many unique titles to batch in a single prompt
BATCH_SIZE = 10

_SYSTEM_PROMPT_TEMPLATE = """\
You are a financial transaction categorizer for an Australian household budget app.
Classify each bank transaction into exactly one category from the provided list.

Rules:
- ONLY use category names from the provided list, spelled exactly as given.
- Positive amounts (+) are CREDITS/INCOME. Negative amounts (-) are EXPENSES.
- Income-type categories are: {income_cats}
- Use income categories only for positive-amount transactions like salary, refunds, interest.
- If you are less than 85% confident, use "Uncategorized" as the category.
- Reply ONLY with a raw JSON array of objects — one per transaction.
- Each object must have exactly three keys:
    "description": copy the description field exactly from the input
    "category": the chosen category name (string)
    "reason": max 8 words explaining why (string)
- No markdown fences, no extra text. Just the JSON array.

Example:
Categories: ["Groceries", "Dining", "Fuel", "Income", "Bills & Fees", "Uncategorized"]
Income categories: ["Income"]
Transactions: [{{"description": "WOOLWORTHS 3042", "amount": "-45.20"}}, {{"description": "EMPLOYER PTY LTD SALARY", "amount": "+2800.00"}}, {{"description": "ZZ MYSTERY CO 9981", "amount": "-12.00"}}]
Output: [{{"description": "WOOLWORTHS 3042", "category": "Groceries", "reason": "Woolworths is a supermarket chain"}}, {{"description": "EMPLOYER PTY LTD SALARY", "category": "Income", "reason": "Salary credit from employer"}}, {{"description": "ZZ MYSTERY CO 9981", "category": "Uncategorized", "reason": "Unknown merchant"}}]
"""


def _build_client():
    """Return an ollama Client pointed at OLLAMA_HOST."""
    if not _OLLAMA_AVAILABLE or _ollama_lib is None:
        return None
    try:
        return _ollama_lib.Client(host=OLLAMA_HOST)
    except Exception:
        return None


def is_ollama_available() -> bool:
    """Quick liveness check — returns True if Ollama responds."""
    client = _build_client()
    if not client:
        return False
    try:
        client.list()
        return True
    except Exception:
        return False


def is_model_available(model: str = OLLAMA_MODEL) -> bool:
    """Check whether the required model is already pulled."""
    client = _build_client()
    if not client:
        return False
    try:
        models = client.list()
        # Filter out None values to avoid 'in' operator error
        names = [m.model for m in models.models if m.model is not None]
        return any(model in n for n in names)
    except Exception:
        return False


def pull_model(model: str = OLLAMA_MODEL) -> bool:
    """Pull the model if not present. Returns True on success."""
    client = _build_client()
    if not client:
        return False
    try:
        client.pull(model)
        return True
    except Exception:
        return False


def _parse_llm_response(text: str) -> dict[str, tuple[str, str]]:
    """
    Extract the JSON array from the LLM response.
    Expects [{description, category, reason}] objects.
    Returns a dict keyed by lowercased description → (category, reason).
    Unrecognised/missing descriptions are silently skipped (caller uses fallback).
    """
    text = re.sub(r"```[a-z]*\n?", "", text).strip()

    def _coerce(result: list) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        for item in result:
            if isinstance(item, dict):
                desc = str(item.get("description", "")).strip().lower()
                cat  = str(item.get("category", "Uncategorized")).strip()
                reason = str(item.get("reason", "")).strip()
                if desc:
                    out[desc] = (cat, reason)
            # Legacy plain-string arrays have no description — skip them
        return out

    def _try_parse(s: str) -> dict[str, tuple[str, str]] | None:
        try:
            result = json.loads(s)
            if isinstance(result, list):
                return _coerce(result)
        except (json.JSONDecodeError, ValueError):
            pass
        return None

    parsed = _try_parse(text)
    if parsed is not None:
        return parsed

    # Fallback: find the outermost [...] block
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if match:
        parsed = _try_parse(match.group())
        if parsed is not None:
            return parsed

    return {}


def _pick_relevant_hints(
    titles: list[str],
    all_hints: dict[str, str],
    top_k: int = 8,
) -> dict[str, str]:
    """
    For each title in the batch, find up to `top_k` most similar keys in
    all_hints using fuzzy matching. Returns a compact dict of the most
    relevant merchant → category pairs without an arbitrary global cap.
    """
    if not all_hints or not titles:
        return {}
    from rapidfuzz import process as fuzz_process, fuzz as _fuzz
    hint_keys = list(all_hints.keys())
    selected: dict[str, str] = {}
    for title in titles:
        if not title:
            continue
        matches = fuzz_process.extract(
            title.upper(),
            [k.upper() for k in hint_keys],
            scorer=_fuzz.WRatio,
            limit=top_k,
            score_cutoff=70,  # high enough to be relevant, low enough to catch variants
        )
        for _matched_str, _score, idx in matches:
            key = hint_keys[idx]
            selected[key.upper()] = all_hints[key]
    return selected


def _fmt_amount(amount) -> str:
    """Format amount as +12.34 or -12.34 string for the prompt."""
    try:
        v = float(amount)
        return f"+{v:.2f}" if v >= 0 else f"{v:.2f}"
    except (TypeError, ValueError):
        return "0.00"


def categorize_batch_ollama(
    items: list[tuple[str, float]],   # (title, amount) pairs
    valid_categories: list[str],
    income_categories: list[str],
    associated_hints: dict[str, str] | None = None,  # title → category hints from DB
    model: str = OLLAMA_MODEL,
) -> list[tuple[str, str, int]]:  # (category, reason, confidence)
    """
    Send a batch of (title, amount) pairs to Ollama.
    Returns list of (category, reason, confidence) tuples.
    """
    client = _build_client()
    if not client or not items:
        return [("Uncategorized", "", 0)] * len(items)

    cats = list(valid_categories)
    if "Uncategorized" not in cats:
        cats.append("Uncategorized")

    income_cats_str = ", ".join(income_categories) if income_categories else "Income"
    system_prompt   = _SYSTEM_PROMPT_TEMPLATE.format(income_cats=income_cats_str)

    # Build relevant merchant hints for this specific batch via fuzzy matching.
    # No global cap — we select the most similar hints to the actual titles.
    batch_titles = [title for title, _ in items]
    hints = _pick_relevant_hints(batch_titles, associated_hints or {})

    tx_list = [
        {"description": title, "amount": _fmt_amount(amount)}
        for title, amount in items
    ]
    user_prompt = (
        f"Categories: {json.dumps(cats)}\n"
        f"Income categories: {json.dumps(income_categories)}\n"
        f"Merchant hints: {json.dumps(hints)}\n"
        f"Transactions: {json.dumps(tx_list)}"
    )

    try:
        response = client.chat(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user",   "content": user_prompt},
            ],
            options={"temperature": 0, "num_predict": 1536},
        )
        raw_text = response.message.content or ""
    except Exception as exc:
        print(f"[ollama] chat error: {exc}", file=sys.stderr)
        return [("Uncategorized", "", 0)] * len(items)

    if not raw_text.strip():
        print("[ollama] empty response from model", file=sys.stderr)
        return [("Uncategorized", "", 0)] * len(items)

    parsed = _parse_llm_response(raw_text)  # dict: lower(description) → (cat, reason)

    if not parsed:
        print(f"[ollama] failed to parse response:\n{raw_text[:300]}", file=sys.stderr)

    results = []
    for title, _ in items:
        cat, reason = parsed.get(title.lower().strip(), ("Uncategorized", ""))
        if cat in cats and cat != "Uncategorized":
            results.append((cat, reason, AI_CONFIDENCE))
        else:
            # Preserve reason even for Uncategorized (visible in notes for debugging)
            results.append(("Uncategorized", reason, 0))
    return results


def categorize_uncategorized(
    transactions: list[dict],
    valid_categories: list[str],
    income_categories: list[str] | None = None,
    associated_hints: dict[str, str] | None = None,
    model: str = OLLAMA_MODEL,
    progress_callback=None,  # callable(batch_num, total_batches, done_unique, total_unique)
) -> list[dict]:
    """
    Run Ollama categorization only on transactions still marked 'Uncategorized'.
    Deduplicates identical titles before sending to the LLM.
    Stores AI reasoning in the 'note' field (prefixed with [AI: ...]).
    Mutates transactions in place, returns the list.
    """
    income_categories = income_categories or ["Income"]
    associated_hints  = associated_hints or {}

    uncategorized_indices = [
        i for i, tx in enumerate(transactions)
        if tx.get("category") == "Uncategorized" or not tx.get("category")
    ]
    if not uncategorized_indices:
        return transactions

    # Deduplicate: collect unique (title, amount) pairs
    seen_titles:   set[str]                         = set()
    unique_items:  list[tuple[str, float]]           = []
    for i in uncategorized_indices:
        tx    = transactions[i]
        title = tx.get("title", "")
        key   = title.lower().strip()
        if key not in seen_titles:
            seen_titles.add(key)
            try:
                amt = float(tx.get("amount", 0))
            except (TypeError, ValueError):
                amt = 0.0
            unique_items.append((title, amt))

    # Process unique titles in batches
    total_batches = max(1, -(-len(unique_items) // BATCH_SIZE))  # ceiling div
    unique_results: dict[str, tuple[str, str, int]] = {}  # key → (cat, reason, conf)
    for batch_num, batch_start in enumerate(range(0, len(unique_items), BATCH_SIZE)):
        batch   = unique_items[batch_start : batch_start + BATCH_SIZE]
        results = categorize_batch_ollama(
            batch, valid_categories, income_categories, associated_hints, model
        )
        for (title, _), (cat, reason, conf) in zip(batch, results):
            unique_results[title.lower().strip()] = (cat, reason, conf)
        if progress_callback:
            done_so_far = min(batch_start + len(batch), len(unique_items))
            progress_callback(batch_num + 1, total_batches, done_so_far, len(unique_items))

    # Apply results back to all matching transactions
    for i in uncategorized_indices:
        tx  = transactions[i]
        key = tx.get("title", "").lower().strip()
        cat, reason, conf = unique_results.get(key, ("Uncategorized", "", 0))
        if cat != "Uncategorized":
            tx["category"]   = cat
            tx["confidence"] = conf
            tx["ai_tagged"]  = True
            # Append AI reason to note field (preserve any existing note)
            if reason:
                existing = tx.get("note", "").strip()
                tx["note"] = f"{existing} [AI: {reason}]".strip() if existing else f"[AI: {reason}]"

    return transactions
