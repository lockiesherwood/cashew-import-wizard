"""
Categorization engine for Cashew Import Wizard.

Priority order:
  1. Exact match against cashew.db associated_titles
  2. Fuzzy match (partial_ratio) against associated_titles  (≥90%)
  3. Built-in keyword rules (Australian-focused)
  4. If nothing hits ≥90% confidence → 'Uncategorized'
"""
from rapidfuzz import fuzz, process as fuzz_process


# ─────────────────────────────────────────────
# Built-in keyword rules
# Each entry: ([keywords], category_name, confidence)
# Keywords are matched as substrings of the lowercased title.
# ─────────────────────────────────────────────

BUILTIN_RULES: list[tuple[list[str], str, int]] = [

    # ── Income ────────────────────────────────────────────────────────
    (["salary", "payroll", "wages", "pay slip", "centrelink", "ato refund",
      "tax refund", "superannuation", "employer"], "Income", 95),

    # ── Transfers (internal — usually want to exclude or tag) ─────────
    (["internal transfer", "inter-bank credit", "inter-bank transfer",
      "transfer to", "transfer from", "bpay"], "Transfer", 95),

    # ── Fuel ──────────────────────────────────────────────────────────
    (["7-eleven", "7eleven", "bp ", " bp-", "shell", "coles express",
      "united petroleum", "united caboolture", "ampol", "puma energy",
      "caltex", "liberty fuel", "metro fuel"], "Fuel", 95),

    # ── Public Transport ──────────────────────────────────────────────
    (["translink", "translink ticketing", "myki", "opal", "go card",
      "public transport", "bus fare", "train fare", "ferry fare",
      "skybus", "airtrain"], "Transit", 95),

    # ── Ride Share / Taxi ─────────────────────────────────────────────
    (["uber ", "ubertrip", "lyft", "didi ", "ola cab", "13cabs",
      "silver service", "yellow cab"], "Transit", 92),

    # ── Groceries ─────────────────────────────────────────────────────
    (["woolworths", "coles ", "aldi ", "iga ", "harris farm",
      "spar ", "costco", "foodworks", "drakes", "friendlies",
      "spudshed", "fruit market", "fresh market"], "Groceries", 95),

    # ── Dining & Cafes ────────────────────────────────────────────────
    (["mcdonald", "macca", "kfc", "hungry jack", "subway", "domino",
      "pizza hut", "nandos", "grill'd", "guzman", "oporto",
      "red rooster", "chicken treat", "roll'd", "zambreros",
      "chatime", "gong cha", "boost juice",
      "bakery", "flourish bakery", "patisserie",
      "cafe ", "coffee", "starbucks", "gloria jean", "muffin break",
      "brumby", "restaurant", "sushi", "noodle", "ramen",
      "thai ", "indian ", "chinese ", "italian ", "kebab",
      "fish & chip", "fish and chip", "takeaway", "take away"], "Dining", 92),

    # ── Subscriptions / Bills & Fees ──────────────────────────────────
    (["microsoft", "msbill", "apple.com", "itunes", "icloud",
      "netflix", "spotify", "amazon prime", "disney+", "disney plus",
      "stan.com", "binge", "foxtel", "paramount+", "youtube premium",
      "adobe", "dropbox", "github", "cloudflare",
      "openai", "chatgpt", "anthropic"], "Bills & Fees", 93),

    (["electricity", "energex", "origin energy", "agl ", "ergon",
      "powershop", "simply energy", "alinta energy",
      "gas bill", "jemena", "atco gas",
      "water bill", "unitywater", "sa water", "yarra valley water",
      "internet", "nbn", "telstra", "optus", "vodafone", "tpg",
      "aussie broadband", "superloop", "aussie bb",
      "amaysim", "boost mobile", "kogan mobile", "woolworths mobile",
      "rates ", "council rates", "body corporate",
      "insurance", "nrma", "racq", "bupa", "medibank", "hbf",
      "ahm ", "nib ", "teachers health"], "Bills & Fees", 94),

    # ── Shopping ──────────────────────────────────────────────────────
    (["amazon", "ebay", "kmart", "target ", "big w", "myer ",
      "david jones", "cotton on", "uniqlo", "h&m", "zara",
      "the iconic", "catch.com", "booktopia", "jb hi-fi",
      "harvey norman", "officeworks", "bunnings",
      "ikea", "spotlight", "lincraft", "rebel sport",
      "priceline", "chemist warehouse", "terry white",
      "ebay.com.au", "gumtree"], "Shopping", 90),

    # ── Health / Medical ──────────────────────────────────────────────
    (["pharmacy", "chemist", "medical centre", "doctor", "gp ",
      "hospital", "pathology", "radiology", "dental", "dentist",
      "optometry", "physio", "physiotherapy", "osteo",
      "skin ", "dermatology", "psychology", "psychologist",
      "bulk bill", "medicare"], "Health", 92),

    # ── Entertainment ─────────────────────────────────────────────────
    (["cinema", "event cinemas", "hoyts", "village cinema", "reading cinema",
      "greater union", "dendy", "palace cinema",
      "ticketek", "ticketmaster", "moshtix", "humanitix",
      "steam ", "steam purchase", "playstation", "xbox", "nintendo",
      "google play", "app store purchase",
      "museum", "gallery", "theme park", "dreamworld", "movie world",
      "sea world", "wet n wild", "australia zoo"], "Entertainment", 93),

    # ── Travel ────────────────────────────────────────────────────────
    (["qantas", "virgin australia", "jetstar", "tigerair", "rex airline",
      "airbnb", "booking.com", "hotels.com", "expedia",
      "trivago", "agoda", "wotif",
      "holiday", "resort", "motel", "hostel",
      "car hire", "hertz", "avis", "budget car", "europcar",
      "thrifty car", "redspot"], "Travel", 92),

    # ── Beauty ────────────────────────────────────────────────────────
    (["hair ", "haircut", "salon", "barber", "nail ", "beauty",
      "spa ", "massage", "waxing", "tan ", "tanning"], "Beauty", 90),

    # ── Gifts ─────────────────────────────────────────────────────────
    (["flower", "florist", "interflora", "1800flowers",
      "gift", "etsy", "present"], "Gifts", 88),

    # ── Work / Business ───────────────────────────────────────────────
    (["officeworks", "staples", "work expense", "business expense",
      "linkedin", "zoom ", "slack ", "atlassian"], "Work", 88),

    # ── Fees (bank/transaction fees) ──────────────────────────────────
    (["intnl tran fee", "international transaction", "atm fee",
      "overdrawn fee", "late fee", "annual fee", "service fee",
      "nab fee", "ing fee", "anz fee", "commbank fee",
      "westpac fee", "interest charge", "dr interest"], "Bills & Fees", 92),
]


class Categorizer:
    """
    Categorizes a transaction title string into a Cashew category name.
    Returns (category_name, confidence_int) where confidence is 0–100.
    """

    CONFIDENCE_THRESHOLD = 90
    # How similar a builtin category name must be to a user category name
    # before we remap it (prevents bad remaps like "Fuel" → "Food").
    REMAP_THRESHOLD = 72

    def __init__(self, cashew_categories: list[dict] | None = None,
                 learned_mappings: dict[str, str] | None = None):
        """
        cashew_categories: list returned by db_reader.read_cashew_db()
          Each dict has keys: name, associated_titles (list[str])
        learned_mappings: dict of { lowercased_title: category_name }
          from learned.py — checked first before any other stage.
        """
        self.cashew_categories = cashew_categories or []
        self._learned: dict[str, str] = learned_mappings or {}

        # Build fast lookup: lowercased associated title → category name
        self._title_to_cat: dict[str, str] = {}
        for cat in self.cashew_categories:
            for title in cat.get("associated_titles", []):
                self._title_to_cat[title.strip().lower()] = cat["name"]

        # Build a remap table: builtin category name → user's category name.
        # If the user has no DB (or no matching category), the builtin name is
        # kept as-is (Cashew will create it on import, which is fine).
        self._builtin_remap: dict[str, str] = {}
        if self.cashew_categories:
            user_cat_names = [c["name"] for c in self.cashew_categories
                              if not c.get("is_subcategory")]
            builtin_cats = {cat for _, cat, _ in BUILTIN_RULES}
            for builtin_name in builtin_cats:
                # Check for an exact match first (case-insensitive)
                lower_builtins = {n.lower(): n for n in user_cat_names}
                if builtin_name.lower() in lower_builtins:
                    self._builtin_remap[builtin_name] = lower_builtins[builtin_name.lower()]
                    continue
                # Fuzzy match against user category names
                result = fuzz_process.extractOne(
                    builtin_name,
                    user_cat_names,
                    scorer=fuzz.token_sort_ratio,
                    score_cutoff=self.REMAP_THRESHOLD,
                )
                if result:
                    self._builtin_remap[builtin_name] = result[0]
                # No match → builtin name stays as-is (will be created on import)

    def _remap(self, category: str) -> str:
        """Translate a builtin category name to the user's equivalent if known."""
        return self._builtin_remap.get(category, category)

    # ── Public API ────────────────────────────────────────────────────

    def categorize(self, title: str) -> tuple[str, int]:
        """Return (category_name, confidence). 'Uncategorized' if < threshold."""
        if not title or not title.strip():
            return "Uncategorized", 0

        title_lower = title.strip().lower()

        # 0. Learned mappings — highest priority (user-confirmed corrections)
        if title_lower in self._learned:
            cat = self._learned[title_lower]
            # Only use if the category is still valid (user may have changed DB)
            if cat in self.get_all_category_names():
                return cat, 100

        # 1. Exact match against user's associated_titles
        if title_lower in self._title_to_cat:
            return self._title_to_cat[title_lower], 100

        # 2. Fuzzy match against user's associated_titles
        # Guard: only fuzzy-match against titles that are at least 5 chars long
        # to prevent short strings (e.g. "Cash", "BPAY") from matching
        # unrelated descriptions via substring containment.
        if self._title_to_cat:
            candidates = {
                k: v for k, v in self._title_to_cat.items() if len(k) >= 5
            }
            if candidates:
                result = fuzz_process.extractOne(
                    title_lower,
                    list(candidates.keys()),
                    scorer=fuzz.WRatio,
                    score_cutoff=self.CONFIDENCE_THRESHOLD,
                )
                if result:
                    matched_title, score, _ = result
                    return candidates[matched_title], int(score)

        # 3. Built-in keyword rules — remap category to user's equivalent
        for keywords, category, confidence in BUILTIN_RULES:
            for kw in keywords:
                if kw in title_lower:
                    return self._remap(category), confidence

        # 4. No match above threshold
        return "Uncategorized", 0

    def batch_categorize(self, transactions: list[dict]) -> list[dict]:
        """
        Categorize a list of transaction dicts in place.
        Adds/overwrites 'category' and 'confidence' keys.
        """
        for tx in transactions:
            cat, conf = self.categorize(tx.get("title", ""))
            tx["category"] = cat
            tx["confidence"] = conf
        return transactions

    def get_all_category_names(self) -> list[str]:
        """Return all unique category names available (user DB + builtin)."""
        builtin = sorted({cat for _, cat, _ in BUILTIN_RULES})
        user_cats = [c["name"] for c in self.cashew_categories]
        combined = list(dict.fromkeys(user_cats + builtin))  # user first, preserve order
        if "Uncategorized" not in combined:
            combined.append("Uncategorized")
        return combined

    def get_income_category_names(self) -> list[str]:
        """Return category names that are marked as income in the user's DB."""
        income = [c["name"] for c in self.cashew_categories if c.get("is_income")]
        # Always include the builtin Income category as a fallback
        if "Income" not in income:
            income.append("Income")
        return income
