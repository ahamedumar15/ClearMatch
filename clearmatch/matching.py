"""Zero-token screening: name normalisation, transliteration, fuzzy matching and identifier checks.

Nothing in this module calls a model. Only customers whose names score above the threshold
become alerts, so most of the book never costs a token.
"""
import re
import unicodedata
from datetime import date

from rapidfuzz import fuzz

# Spelling variants that come from transliteration (Cyrillic, Arabic, Sinhala, Tamil into Latin).
# Applied in order to each lower-case token.
TRANSLITERATION_RULES: list[tuple[str, str]] = [
    (r"ph", "f"),
    (r"kh", "h"),
    (r"ck", "k"),
    (r"c(?=[aou])", "k"),
    (r"w", "v"),
    (r"ou", "u"),
    (r"oo", "u"),
    (r"ee", "i"),
    (r"y", "i"),
    (r"ff$", "v"),
    (r"(.)\1+", r"\1"),  # collapse doubled letters
    (r"ii", "i"),
]

# Whole-token canonical forms for very common names with many spellings.
CANONICAL_TOKENS = {
    "mohamed": "mohamed", "mohammed": "mohamed", "muhammad": "mohamed", "mohamad": "mohamed",
    "muhamad": "mohamed", "muhammed": "mohamed", "mohd": "mohamed", "mohamd": "mohamed",
    "abdul": "abdul", "abdel": "abdul", "abd": "abdul",
}

DEMONYMS = {
    "russian federation": "russian", "russia": "russian",
    "sri lanka": "sri lankan", "ukraine": "ukrainian", "belarus": "belarusian",
    "kazakhstan": "kazakh", "poland": "polish", "moldova": "moldovan",
}


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalise_token(token: str) -> str:
    if token in CANONICAL_TOKENS:
        return CANONICAL_TOKENS[token]
    for pattern, repl in TRANSLITERATION_RULES:
        token = re.sub(pattern, repl, token)
    return token


def name_tokens(name: str) -> list[str]:
    text = _strip_accents(name or "").lower()
    text = re.sub(r"[^a-z\s]", " ", text)
    return [normalise_token(t) for t in text.split() if t]


def _expand_initials(a: list[str], b: list[str]) -> list[str]:
    """Replace single-letter tokens in a with the full token from b that starts with that letter."""
    out, used = [], set()
    for tok in a:
        if len(tok) == 1:
            match = next((t for i, t in enumerate(b) if i not in used and len(t) > 1 and t[0] == tok), None)
            if match:
                used.add(b.index(match))
                out.append(match)
                continue
        out.append(tok)
    return out


def name_score(name_a: str, name_b: str) -> float:
    """Similarity 0-100 between two names after transliteration, order and initials handling."""
    a, b = name_tokens(name_a), name_tokens(name_b)
    if not a or not b:
        return 0.0
    a_exp, b_exp = _expand_initials(a, b), _expand_initials(b, a)
    best = 0.0
    for x, y in ((a, b), (a_exp, b), (a, b_exp)):
        sx, sy = " ".join(x), " ".join(y)
        sort_score = fuzz.token_sort_ratio(sx, sy)
        # token_set rewards a missing middle name, but only when two or more tokens overlap closely.
        set_score = fuzz.token_set_ratio(sx, sy) - 4 if min(len(x), len(y)) >= 2 else 0
        best = max(best, sort_score, set_score)
    return round(best, 1)


def best_name_score(customer_name: str, entry_names: list[str]) -> tuple[float, str]:
    scored = [(name_score(customer_name, n), n) for n in entry_names if n]
    return max(scored, default=(0.0, ""))


# ---------------------------------------------------------------- identifiers

def _norm_id(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def _norm_nationality(value: str) -> str:
    v = (value or "").strip().lower()
    return DEMONYMS.get(v, v)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


_DATE_PATTERNS = [
    (r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", lambda m: (m[1], m[2], m[3])),          # 1971-08-22
    (r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", lambda m: (m[3], m[2], m[1])),          # 22/08/1971
    (r"(\d{1,2})\s+([A-Za-z]{3,})\.?,?\s+(\d{4})", lambda m: (m[3], m[2], m[1])),    # 22 Aug 1971
    (r"([A-Za-z]{3,})\.?\s+(\d{1,2}),?\s+(\d{4})", lambda m: (m[3], m[1], m[2])),    # August 22, 1971
]


def _parse_dob(value: str) -> date | int | None:
    """A full date, a bare year, or None when the text is not a readable date."""
    v = (value or "").strip()
    if re.fullmatch(r"\d{4}", v):
        return int(v)
    for pattern, order in _DATE_PATTERNS:
        m = re.fullmatch(pattern, v)
        if not m:
            continue
        year, month, day = order(m)
        if not month.isdigit():
            month = _MONTHS.get(month[:3].lower())
            if month is None:
                return None
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            return None
    return None


def normalise_dob(value: str) -> str:
    """YYYY-MM-DD, YYYY, or "" when the date cannot be read (so it counts as missing, never as a conflict)."""
    parsed = _parse_dob(value)
    if parsed is None:
        return ""
    return str(parsed) if isinstance(parsed, int) else parsed.isoformat()


def _dates_in(text: str) -> set[str]:
    """Every readable date written anywhere in the text, in YYYY-MM-DD form."""
    found = {normalise_dob(m[0]) for pattern, _ in _DATE_PATTERNS for m in re.finditer(pattern, text)}
    return found - {""}


def _dob_in(value: str, text: str) -> bool:
    """True when the date (or bare year) is written somewhere in the text, in any common format."""
    dob = normalise_dob(value)
    if re.fullmatch(r"\d{4}", dob):
        return re.search(rf"\b{dob}\b", text) is not None
    return dob in _dates_in(text)


def compare_dob(customer_dob: str, entry_dob: str) -> str:
    """match, partial (could be the same person), mismatch, or missing (absent or unreadable)."""
    c, e = _parse_dob(customer_dob), _parse_dob(entry_dob)
    if c is None or e is None:
        return "missing"
    if isinstance(c, int) or isinstance(e, int):  # year only on one side
        year_c = c if isinstance(c, int) else c.year
        year_e = e if isinstance(e, int) else e.year
        return "partial" if year_c == year_e else "mismatch"
    if c == e:
        return "match"
    # Typing slips: day and month swapped, or one day out. Close enough that a human must look.
    swapped = c.year == e.year and c.month == e.day and c.day == e.month
    if swapped or abs((c - e).days) == 1:
        return "partial"
    return "mismatch"


def compare_ids(customer: dict, entry_ids: list[str]) -> str:
    cust_ids = {_norm_id(customer.get("passport_no", "")), _norm_id(customer.get("nic", ""))} - {""}
    ent_ids = {_norm_id(i) for i in entry_ids} - {""}
    if not cust_ids or not ent_ids:
        return "missing"
    # Containment, not equality: extracted IDs can carry a label ("Passport no: N4471932").
    hit = any(c == e or (len(c) >= 6 and c in e) for c in cust_ids for e in ent_ids)
    return "match" if hit else "mismatch"


def compare_nationality(customer_nat: str, entry_nat: str) -> str:
    c, e = _norm_nationality(customer_nat), _norm_nationality(entry_nat)
    if not c or not e:
        return "missing"
    return "match" if c == e else "mismatch"


def compare_identifiers(customer: dict, entry: dict) -> dict:
    return {
        "dob": compare_dob(customer.get("dob", ""), entry.get("dob", "")),
        "id": compare_ids(customer, entry.get("id_numbers", [])),
        "nationality": compare_nationality(customer.get("nationality", ""), entry.get("nationality", "")),
    }


def has_hard_conflict(cmp: dict) -> bool:
    """True when DOB or ID clearly differs and nothing hard matches: the alert is routine."""
    conflict = cmp["dob"] == "mismatch" or cmp["id"] == "mismatch"
    hard_match = cmp["dob"] == "match" or cmp["id"] == "match"
    return conflict and not hard_match


def expected_decision(cmp: dict) -> str:
    """The written decision rules, applied in code. Used by the mock model and the policy check."""
    if cmp["dob"] == "match" and (cmp["id"] == "match" or cmp["nationality"] == "match"):
        return "RECOMMEND_FREEZE"
    if has_hard_conflict(cmp):
        return "CLEAR"
    return "ESCALATE"


# ---------------------------------------------------------------- extraction check

def verify_extraction(entry: dict, notice_text: str) -> list[str]:
    """The extracted fields that cannot be found in the notice text, in a fixed order.

    A misread DOB or ID would show the designated person's own record as a conflict and could clear them,
    so every value the model extracted must be traceable to the notice. Blank values are not checked:
    a missing identifier can only escalate, never clear.
    """
    notice_tokens = set(name_tokens(notice_text))
    notice_compact = _norm_id(notice_text)

    def name_found(name: str) -> bool:
        return all(t in notice_tokens for t in name_tokens(name))

    unverified = []
    if not name_found(entry.get("primary_name", "")):
        unverified.append("primary_name")
    if not all(name_found(a) for a in entry.get("aliases", [])):
        unverified.append("aliases")
    if (entry.get("dob") or "").strip() and not _dob_in(entry["dob"], notice_text):
        unverified.append("dob")
    if not all(_norm_id(i) in notice_compact for i in entry.get("id_numbers", []) if _norm_id(i)):
        unverified.append("id_numbers")
    reference = _norm_id(entry.get("reference", ""))
    if reference and reference not in notice_compact:
        unverified.append("reference")
    return unverified


def field_comparison(customer: dict, entry: dict, name_score: float) -> list[dict]:
    """The customer and the designated person side by side, one row per field, for the officer's review."""
    cmp = compare_identifiers(customer, entry)
    names = ", ".join([entry.get("primary_name", ""), *entry.get("aliases", [])])
    ids = [i for i in (customer.get("passport_no", ""), customer.get("nic", "")) if i]
    return [
        {"field": "Name", "customer": customer.get("full_name", ""), "designated": names,
         "result": "match" if name_score >= 99 else "similar"},
        {"field": "Date of birth", "customer": customer.get("dob", ""), "designated": entry.get("dob", ""),
         "result": cmp["dob"]},
        {"field": "ID numbers", "customer": ", ".join(ids), "designated": ", ".join(entry.get("id_numbers", [])),
         "result": cmp["id"]},
        {"field": "Nationality", "customer": customer.get("nationality", ""), "designated": entry.get("nationality", ""),
         "result": cmp["nationality"]},
    ]
