"""
CSV Parsers for Cashew Import Wizard.
Handles auto-detection and normalization for ING, NAB, and generic bank formats.
"""
import csv
import io
import re
from datetime import datetime


# ─────────────────────────────────────────────
# Known bank format definitions
# ─────────────────────────────────────────────

KNOWN_FORMATS = {
    "ING": {
        "display_name": "ING Australia",
        "header_signature": ["Date", "Description", "Credit", "Debit", "Balance"],
        "mapping": {
            "date_col": "Date",
            "date_format": "%d/%m/%Y",
            "amount_type": "split",
            "credit_col": "Credit",
            "debit_col": "Debit",
            "title_col": "Description",
            "merchant_col": "",
            "note_col": "",
            "account_col": "",
            "clean_title": True,
        },
    },
    "NAB": {
        "display_name": "NAB (National Australia Bank)",
        "header_signature": ["Date", "Amount", "Account Number"],  # match first 3
        "mapping": {
            "date_col": "Date",
            "date_format": "%d %b %y",
            "amount_type": "single",
            "amount_col": "Amount",
            "credit_col": "",
            "debit_col": "",
            "title_col": "Transaction Details",
            "merchant_col": "Merchant Name",
            "note_col": "Transaction Type",
            "account_col": "",
            "clean_title": False,
        },
    },
}

DATE_FORMAT_PRESETS = [
    {"label": "DD/MM/YYYY (e.g. 14/04/2026)", "value": "%d/%m/%Y"},
    {"label": "DD/MM/YY (e.g. 14/04/26)", "value": "%d/%m/%y"},
    {"label": "DD-MM-YYYY (e.g. 14-04-2026)", "value": "%d-%m-%Y"},
    {"label": "DD-MM-YY (e.g. 14-04-26)", "value": "%d-%m-%y"},
    {"label": "DD Mon YY (e.g. 13 Apr 26)", "value": "%d %b %y"},
    {"label": "DD Mon YYYY (e.g. 13 Apr 2026)", "value": "%d %b %Y"},
    {"label": "YYYY-MM-DD (e.g. 2026-04-14)", "value": "%Y-%m-%d"},
    {"label": "MM/DD/YYYY (e.g. 04/14/2026)", "value": "%m/%d/%Y"},
]


# ─────────────────────────────────────────────
# Detection
# ─────────────────────────────────────────────

def detect_format(headers: list[str]) -> str:
    """Return format key ('ING', 'NAB', 'UNKNOWN') based on header row."""
    cleaned = [h.strip() for h in headers if h.strip()]
    for fmt_key, fmt in KNOWN_FORMATS.items():
        sig = fmt["header_signature"]
        if cleaned[: len(sig)] == sig:
            return fmt_key
    return "UNKNOWN"


def get_suggested_mapping(fmt_key: str) -> dict:
    """Return the pre-filled mapping dict for a known format, or empty defaults."""
    if fmt_key in KNOWN_FORMATS:
        return KNOWN_FORMATS[fmt_key]["mapping"].copy()
    return {
        "date_col": "",
        "date_format": "%d/%m/%Y",
        "amount_type": "single",
        "amount_col": "",
        "credit_col": "",
        "debit_col": "",
        "title_col": "",
        "merchant_col": "",
        "note_col": "",
        "account_col": "",
        "clean_title": False,
    }


# ─────────────────────────────────────────────
# Parsing
# ─────────────────────────────────────────────

def parse_csv(content: str) -> tuple[str, list[str], list[dict]]:
    """
    Parse raw CSV string. Returns (detected_format, columns, rows).
    Strips BOM and skips blank rows. Filters empty header columns.
    """
    reader = csv.DictReader(io.StringIO(content))
    raw_headers = list(reader.fieldnames or [])
    # Filter out empty/whitespace column names (e.g. NAB has an empty 4th column)
    clean_headers = [h.strip() for h in raw_headers if h.strip()]

    rows = []
    for row in reader:
        # Rebuild row with cleaned keys only
        clean_row = {k.strip(): v for k, v in row.items() if k and k.strip()}
        # Skip totally empty rows
        if any(v and v.strip() for v in clean_row.values()):
            rows.append(clean_row)

    detected = detect_format(clean_headers)
    return detected, clean_headers, rows


# ─────────────────────────────────────────────
# Title cleaning (for ING-style verbose descriptions)
# ─────────────────────────────────────────────

# Patterns that follow the merchant name in ING descriptions
_TITLE_CLEANUP_RE = re.compile(
    r"\s*-\s*(Visa Purchase|Mastercard Purchase|EFTPOS Purchase|BPAY|"
    r"Receipt|Internal Transfer|Salary Deposit|Salary|"
    r"Savings Maximiser|Bonus Interest|Interest Credit|Direct Debit)"
    r".*",
    re.IGNORECASE,
)

def clean_ing_title(raw: str) -> str:
    """Strip banking boilerplate from ING description strings."""
    cleaned = _TITLE_CLEANUP_RE.sub("", raw).strip()
    return cleaned if cleaned else raw.strip()


# ─────────────────────────────────────────────
# Normalization
# ─────────────────────────────────────────────

def _parse_float(val: str) -> float:
    """Safely parse a float, removing commas and handling empty strings."""
    if not val:
        return 0.0
    try:
        return float(val.replace(",", "").strip())
    except ValueError:
        return 0.0


def _parse_date(date_str: str, fmt: str) -> str:
    """
    Parse date_str with fmt and return Cashew format: 'YYYY-MM-DD HH:MM:SS.000'.
    Falls back to the raw string if parsing fails.
    """
    date_str = date_str.strip()
    try:
        dt = datetime.strptime(date_str, fmt)
        return dt.strftime("%Y-%m-%d %H:%M:%S.000")
    except ValueError:
        return date_str


def normalize_transactions(rows: list[dict], mapping: dict, account_name: str = "") -> list[dict]:
    """
    Convert raw CSV rows to normalized Cashew transaction dicts using the
    provided column mapping configuration.

    mapping keys:
        date_col        : str  - CSV column name for date
        date_format     : str  - strptime format string
        amount_type     : 'single' | 'split'
        amount_col      : str  - for 'single' type
        credit_col      : str  - for 'split' type (positive values)
        debit_col       : str  - for 'split' type (negative values, stored as-is or abs)
        title_col       : str  - primary title/description column
        merchant_col    : str  - if set, preferred over title_col when non-empty
        note_col        : str  - optional note column
        account_col     : str  - optional account name column
        clean_title     : bool - apply ING-style regex cleanup to title
    """
    transactions = []

    for row in rows:
        try:
            # ── Date ──────────────────────────────────────────────────
            date_raw = row.get(mapping.get("date_col", ""), "")
            date_out = _parse_date(date_raw, mapping.get("date_format", "%d/%m/%Y"))

            # ── Amount ────────────────────────────────────────────────
            if mapping.get("amount_type") == "split":
                credit = _parse_float(row.get(mapping.get("credit_col", ""), ""))
                debit  = _parse_float(row.get(mapping.get("debit_col", ""), ""))
                # Debits from ING are stored as negative numbers in the CSV already
                # (e.g. -50.00), so we just sum them.
                if debit < 0:
                    amount = credit + debit          # credit positive, debit already negative
                else:
                    amount = credit - debit          # debit column stores absolute value
            else:
                amount = _parse_float(row.get(mapping.get("amount_col", ""), ""))

            # ── Title ─────────────────────────────────────────────────
            title = ""
            merchant_col = mapping.get("merchant_col", "")
            if merchant_col:
                title = row.get(merchant_col, "").strip()
            if not title:
                title = row.get(mapping.get("title_col", ""), "").strip()
            if mapping.get("clean_title") and title:
                title = clean_ing_title(title)

            # ── Note ──────────────────────────────────────────────────
            note = ""
            note_col = mapping.get("note_col", "")
            if note_col:
                note = row.get(note_col, "").strip()

            # ── Account ───────────────────────────────────────────────
            account = account_name
            account_col = mapping.get("account_col", "")
            if account_col and not account_name:
                account = row.get(account_col, "").strip()

            if not title and not amount:
                continue  # skip completely empty rows

            transactions.append({
                "date":       date_out,
                "amount":     round(amount, 2),
                "title":      title,
                "note":       note,
                "account":    account,
                "category":   "",
                "confidence": 0,
                "include":    True,
            })

        except Exception:
            continue  # skip malformed rows silently

    return transactions
