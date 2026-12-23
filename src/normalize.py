"""Normalization utilities: Indian & plain-language amounts, dates, narrations, builder matching."""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

from src.config import (
    BUILDER_MASTER_PATH,
    BUILDER_MATCH_AUTO_THRESHOLD,
    BUILDER_MATCH_REVIEW_THRESHOLD,
)


# ---------------------------------------------------------------------------
# Amount parsing (Indian grouping, malformed commas, plain-language units)
# ---------------------------------------------------------------------------

_UNIT_MULTIPLIERS = {
    "cr": Decimal("10000000"),
    "crore": Decimal("10000000"),
    "crores": Decimal("10000000"),
    "l": Decimal("100000"),
    "lac": Decimal("100000"),
    "lacs": Decimal("100000"),
    "lakh": Decimal("100000"),
    "lakhs": Decimal("100000"),
    "k": Decimal("1000"),
}

_PLAIN_LANG_AMOUNT_RE = re.compile(
    r"(?:(?:Rs\.?|INR|₹)\s*)?(\d+(?:\.\d+)?)\s*(crores?|cr\b|lakhs?|lacs?|l\b|k\b)",
    re.IGNORECASE,
)

# Valid numeric strings: plain (1138000.00), Indian (12,16,000.00), Western (621,488.34),
# or malformed missed-comma (1,83490.00) or /- suffix (1,03,000/-).
_NUMERIC_CLEAN_RE = re.compile(r"^[0-9][0-9,\s]*(\.\d{1,2})?$")


def parse_amount(raw: str) -> tuple[Optional[Decimal], list[str]]:
    """Parse Indian, international, slightly malformed, or plain-language amounts.

    Returns (Decimal quantized to 2dp or None, list of warning flags).
    Never guesses masked values like '########'.
    """
    flags: list[str] = []
    if raw is None:
        return None, ["missing_amount"]

    text = raw.replace("\xa0", " ").strip()
    if not text:
        return None, ["missing_amount"]

    # Excel overflow / masked amount trap (Test 03 Lotusfield '########')
    if "#" in text:
        return None, ["masked_amount_excel_hash"]

    # Approximate language flag (e.g. "approx 3 lakh")
    if re.search(r"\b(approx|approximately|around|~)\b", text, re.IGNORECASE):
        flags.append("approximate_amount")

    # Strip trailing "/-" or currency prefixes before checking plain language
    cleaned = re.sub(r"^\s*(?:Rs\.?|INR|AED|AUD|SGD|USD|₹)\s*", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"/-$", "", cleaned.strip())
    # Strip trailing CR/DR markers ONLY when separated by whitespace (NOT '1.02 Cr'!)
    # Rule: 'Cr' attached after a number like '1.02 Cr' means crore (10,000,000), not credit.
    m_unit = _PLAIN_LANG_AMOUNT_RE.search(cleaned)
    if m_unit:
        # Ensure we don't confuse "4,00,610.00 CR" (credit marker) with crore:
        # If the number contains commas or has 2 decimals and is followed by "CR" with no "Rs" and value >= 1000,
        # treat trailing CR as direction marker, not crore.
        num_str = m_unit.group(1)
        unit = m_unit.group(2).lower()
        val = Decimal(num_str)
        if unit in {"cr", "l"} and ("," in cleaned or (val >= Decimal("1000") and "." in num_str)):
            # Looks like "12,500.00 CR", strip trailing CR instead
            cleaned = re.sub(r"\s+(?:CR|DR)$", "", cleaned, flags=re.IGNORECASE).strip()
        else:
            mult = _UNIT_MULTIPLIERS[unit]
            result = (val * mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            flags.append("plain_language_amount")
            return result, flags

    # Collapse stray whitespace around commas/decimals (Test 06: "1,12,\n690.00", "2,18,890.\n00")
    s = re.sub(r"\s*([,\.])\s*", r"\1", cleaned)
    s = re.sub(r"\s+(?:CR|DR|Dr|Cr)$", "", s).strip()
    s = s.replace(" ", "")

    if not s:
        return None, ["missing_amount"]

    # OCR common misreads only as a flag (do not silently corrupt valid digits)
    if not _NUMERIC_CLEAN_RE.match(s):
        return None, flags + ["invalid_amount_format"]

    # Check comma grouping regularity: Indian (xx,xx,xxx) or Western (xxx,xxx)
    int_part = s.split(".")[0]
    if "," in int_part:
        groups = int_part.split(",")
        indian_ok = (len(groups[-1]) == 3 and all(len(g) == 2 for g in groups[1:-1]) and 1 <= len(groups[0]) <= 2)
        western_ok = (len(groups[-1]) == 3 and all(len(g) == 3 for g in groups[1:-1]) and 1 <= len(groups[0]) <= 3)
        if not (indian_ok or western_ok):
            flags.append("irregular_comma_grouping")

    no_commas = s.replace(",", "")
    try:
        dec = Decimal(no_commas).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None, flags + ["invalid_amount_format"]

    return dec, flags


def parse_plain_language_amount(text: str) -> tuple[Optional[Decimal], list[str]]:
    """Extract the first amount (plain-language or numeric) from free-form text."""
    # Check plain-language first ("4.5 lakh", "1.02 Cr", "3.75 L", "approx 3 lakh")
    m = re.search(
        r"(?:(approx(?:imately)?|around|~)\s*)?(?:Rs\.?|INR|AED|AUD|SGD|₹)?\s*(\d+(?:\.\d+)?)\s*(crores?|cr\b|lakhs?|lacs?|l\b)",
        text,
        re.IGNORECASE,
    )
    if m:
        raw = m.group(0)
        return parse_amount(raw)
    # Otherwise numeric with optional commas and decimals / /-
    m2 = re.search(r"(?:Rs\.?|INR|AED|AUD|SGD|₹)?\s*([0-9][0-9,\s]*(?:\.\d{1,2})?)\s*(?:/-)?", text, re.IGNORECASE)
    if m2:
        return parse_amount(m2.group(1))
    return None, ["missing_amount"]


# ---------------------------------------------------------------------------
# Date parsing (DD/MM/YYYY, DD/MM/YY, DD-MMM-YYYY, DD.MM.YYYY, relative words)
# ---------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def parse_date(raw: str, anchor_date: Optional[date] = None) -> tuple[Optional[str], list[str]]:
    """Parse dates into ISO YYYY-MM-DD.

    Relative words ('today', 'yesterday') resolve strictly against `anchor_date`
    (the date stated in the email body), never against the email send date.
    """
    flags: list[str] = []
    if not raw:
        return None, ["missing_date"]

    s = re.sub(r"\s+", " ", raw.replace("\xa0", " ")).strip()
    low = s.lower()

    if low in {"today", "aaj"}:
        if anchor_date:
            flags.append("relative_date_resolved")
            return anchor_date.isoformat(), flags
        return None, ["relative_date_no_anchor"]
    if low in {"yesterday", "kal"}:
        if anchor_date:
            flags.append("relative_date_resolved")
            return (anchor_date - timedelta(days=1)).isoformat(), flags
        return None, ["relative_date_no_anchor"]

    # Pattern 1: DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY, DD/MM/YY
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d).isoformat(), flags
        except ValueError:
            return None, ["invalid_date"]

    # Pattern 2: DD-MMM-YYYY, DD MMM YYYY, DDMMMYY (e.g. 04-Dec-2026, 12 Dec 26, 13DEC26)
    m = re.fullmatch(r"(\d{1,2})[\s\-/]*([A-Za-z]{3,9})[\s\-/]*(\d{2,4})", s)
    if m:
        d = int(m.group(1))
        mo = _MONTHS.get(m.group(2).lower())
        y = int(m.group(3))
        if y < 100:
            y += 2000
        if mo:
            try:
                return date(y, mo, d).isoformat(), flags
            except ValueError:
                return None, ["invalid_date"]

    # Pattern 3: DD/MM (missing year, e.g. Test 04 "dated 09/12") -> infer year from anchor_date
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})", s)
    if m and anchor_date:
        d, mo = int(m.group(1)), int(m.group(2))
        try:
            flags.append("year_inferred_from_anchor")
            return date(anchor_date.year, mo, d).isoformat(), flags
        except ValueError:
            return None, ["invalid_date"]

    return None, ["invalid_date"]


# ---------------------------------------------------------------------------
# Invoice & Reference extraction helpers
# ---------------------------------------------------------------------------

_INV_RE = re.compile(r"\bINV(?:OICE)?\s*[:#\-]?\s*(\d{2,6})\b", re.IGNORECASE)
_REF_TOKEN_RE = re.compile(
    r"\b("
    r"[A-Z]{4}[NR]5?\d{12,16}"  # NEFT/RTGS UTRs like MERBN62026120773608, DLTNR52026120624385
    r"|CMS\d{8,14}"
    r"|CGB\d{6,10}"
    r"|DC\d{6,10}"
    r"|FAST\d{6,10}"
    r"|\d{12}"                  # IMPS / INFT 12-digit refs
    r")\b"
)


def extract_invoice_refs(text: str) -> list[str]:
    found = []
    for m in _INV_RE.finditer(text or ""):
        inv = f"INV {m.group(1)}"
        if inv not in found:
            found.append(inv)
    return found


def clean_narration_to_builder_raw(narration: str) -> str:
    """Extract the payer/builder name substring from bank narration formats.

    Handles:
      - INF/INFT/<ref>/<BUILDER>/INV <n>
      - CMS/<ref>/<BUILDER>
      - NEFT INWARD <ref> <BUILDER>
      - NEFT-<ref>-<BUILDER>-<PURPOSE>
      - RTGS CR-<ifsc>-<BUILDER>-SAMPLE YARDS-<ref>
      - IMPS-<ref>-<BUILDER>-<PURPOSE>
      - BY CLG <chq> <BUILDER>
      - Inward Remittance ... /ORDERING CUSTOMER <BUILDER> PO BOX ...
      - 3rd Party Account Transfer Channel Ref: <ref> <BUILDER>
      - DIRECT CREDIT <ref> <BUILDER>
      - FAST PAYMENT <ref> <BUILDER>
      - REVERSAL <ref> <BUILDER>
    """
    if not narration:
        return ""
    s = re.sub(r"\s+", " ", narration.replace("\xa0", " ")).strip()

    # Dubai inward remittance format
    m = re.search(r"/ORDERING CUSTOMER\s+(.+?)(?:\s+PO BOX|\s+/PURPOSE|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    m = re.search(r"Inward Remittance.*?REF\s+[A-Z0-9]+\s+(.+?)(?:\s+PO BOX|\s+/PURPOSE|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    m = re.search(r"3rd Party Account Transfer\s+Channel\s+Ref:\s*[A-Z0-9]+\s+(.+)$", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # INF/INFT/<ref>/<BUILDER>/INV ... (allow OCR space inside ref or '/' -> 'I' before INV)
    m = re.search(r"INF/INFT/[\d\s]+/([^/]+?)(?:/\s*INV|\bIINV\b|$)", s, re.IGNORECASE)
    if m:
        return re.sub(r"\b(PVT)(LTD)\b", r"\1 \2", m.group(1), flags=re.IGNORECASE).strip(" -/")

    # CMS/<ref>/<BUILDER> or CMS//<BUILDER>
    m = re.search(r"CMS/+[A-Z0-9]*\s*/+\s*([^/]+)", s, re.IGNORECASE)
    if m:
        b = re.sub(r"\s*REF\s+[A-Z0-9]+.*$", "", m.group(1), flags=re.IGNORECASE)
        return b.strip(" -/")

    # RTGS CR-<bankcode>-<BUILDER>-SAMPLE YARDS...
    m = re.search(r"RTGS\s+CR\s*-\s*[A-Z0-9]+\s*-\s*(.+?)(?:\s*-\s*SAMPLE\s+YARDS|\s*-\s*[A-Z]{4}R\d+|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # IMPS-<ref>-<BUILDER>-<purpose>
    m = re.search(r"IMPS[\s\-]+\d+[\s\-]+(.+?)(?:[\s\-]+(?:UNIT BOOKING FEE|FINAL BILL|MILESTONE\s*\d+|BROKERAGE|OCT\d+|NOV\d+|DEC\d+|INV\s*\d+)|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # NEFT-<ref>-<BUILDER>-<purpose>
    # Reference tokens must contain at least one digit so 10+ letter builder names
    # like SILVERTERN or BRINDAVELLE are never mistaken for a UTR!
    m = re.search(
        r"NEFT[\s\-]+(?:(?=[A-Z0-9]*\d)[A-Z0-9]{10,22}[\s\-]+)?(.+?)(?:[\s\-]+(?:UNIT BOOKING FEE|FINAL BILL|MILESTONE\s*\d+|BROKERAGE(?:\s+[A-Z0-9]+)?|OCT\d+\s+PAYOUT|NOV\d+\s+PAYOUT|DEC\d+\s+PAYOUT|INV\s*\d+)|$)",
        s,
        re.IGNORECASE,
    )
    if m and "INWARD" not in m.group(1).upper()[:10] and "RETURN" not in s.upper()[:15]:
        cand = re.sub(r"^INWARD\s+(?:(?=[A-Z0-9]*\d)[A-Z0-9]{10,22}\s+)?", "", m.group(1), flags=re.IGNORECASE)
        cand = re.sub(r"\s+AMOUNT TOWARDS TOTAL.*$", "", cand, flags=re.IGNORECASE)
        cand = re.sub(r"\s*REF\s+[A-Z0-9]+.*$", "", cand, flags=re.IGNORECASE)
        return cand.strip(" -/")

    # NEFT INWARD <ref> <BUILDER>
    m = re.search(r"NEFT\s+INWARD\s+(?:(?=[A-Z0-9]*\d)[A-Z0-9]{10,22}\s+)?(.+?)(?:\s+AMOUNT TOWARDS TOTAL|\s*REF\s+[A-Z0-9]+|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # BY CLG <chq> <BUILDER>
    m = re.search(r"BY\s+CLG\s+(?:\d{4,8}\s+)?(.+?)(?:\s*REF\s+[A-Z0-9]+|$)", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # DIRECT CREDIT <ref> <BUILDER>
    m = re.search(r"DIRECT\s+CREDIT\s+[A-Z0-9]+\s+(.+)$", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # FAST PAYMENT <ref> <BUILDER>
    m = re.search(r"FAST\s+PAYMENT\s+[A-Z0-9]+\s+(.+)$", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    # REVERSAL <ref> <BUILDER>
    m = re.search(r"REVERSAL\s+[A-Z0-9]+\s+(.+)$", s, re.IGNORECASE)
    if m:
        return m.group(1).strip(" -/")

    return s


# ---------------------------------------------------------------------------
# Builder master list & fuzzy matching (with SPV / project-company aliases)
# ---------------------------------------------------------------------------

def _norm_company(s: str) -> str:
    """Normalize company name for matching without losing brand identity."""
    t = s.lower().replace("&", " and ")
    t = re.sub(r"\bpvtltd\b", "pvt ltd", t)
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    # Standardize common legal suffixes so truncated bank narrations match cleanly
    t = re.sub(r"\b(private|pvt|limited|ltd|llp|llc|l l c|pty|pte|pri|priv|lim|fina|priva|constructio)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


@dataclass
class BuilderMatch:
    canonical: str
    score: float
    matched_alias: str
    method: str  # "exact" | "exact_alias" | "fuzzy_high" | "fuzzy_low" | "unmatched"


class BuilderMatcher:
    """Matches raw bank/mail builder names against the master alias table.

    Built from the official table shared in Test 01 (45 builders, including
    SPV / project-company aliases such as Bluequarry -> Halcyra).
    Never guesses: unmatched or low-score candidates stay empty and trigger review.
    """

    def __init__(self, master_path: Path = BUILDER_MASTER_PATH):
        self.master_path = master_path
        self.canonical_to_aliases: dict[str, list[str]] = {}
        self._alias_index: list[tuple[str, str, str]] = []  # (norm_alias, raw_alias, canonical)
        if master_path.exists():
            self.load(master_path)

    def load(self, path: Path) -> None:
        self.canonical_to_aliases.clear()
        self._alias_index.clear()
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                canon = row["canonical_builder"].strip()
                raw_aliases = [a.strip() for a in row["aliases"].split(";") if a.strip()]
                all_names = [canon] + raw_aliases
                self.canonical_to_aliases[canon] = raw_aliases
                for nm in all_names:
                    norm = _norm_company(nm)
                    if norm:
                        self._alias_index.append((norm, nm, canon))

    def match(self, builder_raw: str) -> BuilderMatch:
        if not builder_raw or not builder_raw.strip():
            return BuilderMatch("", 0.0, "", "unmatched")

        norm_q = _norm_company(builder_raw)
        if not norm_q or len(norm_q) < 3:
            return BuilderMatch("", 0.0, "", "unmatched")

        # 1. Exact normalized match against canonical name or official alias
        for norm_a, raw_a, canon in self._alias_index:
            if norm_q == norm_a:
                kind = "exact" if raw_a.lower() == canon.lower() else "exact_alias"
                return BuilderMatch(canon, 100.0, raw_a, kind)

        # 2. Exact prefix match for truncated bank narrations (e.g. "Zenkora Estates Priva",
        #    "Indravelle Buildcon L", "Stonewick Constructio", "Kestovar Housing Fina")
        # Require at least 2 words OR the entire query >= 8 chars so "Kestovar" doesn't collide
        # between Kestovar Finance and Kestovar Housing!
        prefix_hits: list[tuple[str, str]] = []
        if len(norm_q) >= 8:
            for norm_a, raw_a, canon in self._alias_index:
                if norm_a.startswith(norm_q) and canon not in {c for _, c in prefix_hits}:
                    prefix_hits.append((raw_a, canon))
        if len(prefix_hits) == 1:
            raw_a, canon = prefix_hits[0]
            return BuilderMatch(canon, 95.0, raw_a, "exact_prefix")

        # 3. Fuzzy match using token_sort_ratio + brand-token guard.
        # Generic industry words like "buildcon", "estates", "projects", "homes", "realty"
        # must NEVER cause an unknown builder (e.g. "Pellorin Buildcon") to falsely match
        # a known builder (e.g. "Wyndelle Buildcon")!
        _GENERIC_WORDS = {
            "buildcon", "developers", "estates", "projects", "homes", "realty",
            "lifespaces", "infra", "infratech", "habitat", "promoters", "builders",
            "and", "township", "properties", "capital", "services", "real", "estate",
            "realcon", "constructions", "living", "residences", "land", "holdings",
            "ventures", "interiors", "finance", "housing",
        }

        def _brand_core(norm: str) -> str:
            toks = [t for t in norm.split() if t not in _GENERIC_WORDS]
            return " ".join(toks) if toks else norm

        # Track both combined score and brand-core score so "Velmora" doesn't arbitrarily
        # pick "Velmora Estates" over "Velmora Interiors" just because "estates" is shorter!
        q_core = _brand_core(norm_q)
        best_by_canon: dict[str, tuple[float, float, str]] = {}
        for norm_a, raw_a, canon in self._alias_index:
            a_core = _brand_core(norm_a)
            core_score = max(fuzz.ratio(q_core, a_core), fuzz.token_sort_ratio(q_core, a_core))
            # If the distinctive brand core doesn't match strongly, reject false generic-suffix overlap
            if core_score < 65.0:
                continue
            s_sort = fuzz.token_sort_ratio(norm_q, norm_a)
            s_ratio = fuzz.ratio(norm_q, norm_a)
            score = max(s_sort, s_ratio)
            # Combine gently so both core brand and disambiguator (e.g. Estates vs Interiors) matter
            score = 0.65 * score + 0.35 * core_score
            if len(norm_q.split()) >= 1 and norm_a.startswith(norm_q):
                score = max(score, 90.0 if len(norm_q.split()) >= 2 else 82.0)
            prev = best_by_canon.get(canon)
            if prev is None or score > prev[0]:
                best_by_canon[canon] = (score, core_score, raw_a)

        ranked = sorted(best_by_canon.items(), key=lambda kv: kv[1][0], reverse=True)
        if not ranked:
            return BuilderMatch("", 0.0, "", "unmatched")

        top_canon, (top_score, top_core, top_alias) = ranked[0]
        second_score = ranked[1][1][0] if len(ranked) > 1 else 0.0
        second_core = ranked[1][1][1] if len(ranked) > 1 else 0.0

        # Ambiguity guard: if query is only the shared brand token ("Velmora", "Kestovar")
        # and two distinct builders share that exact brand core, never guess!
        if norm_q == q_core and len(ranked) > 1 and top_core >= 90.0 and second_core >= 90.0:
            return BuilderMatch("", top_score, top_alias, "fuzzy_low")

        if top_score >= BUILDER_MATCH_AUTO_THRESHOLD and (top_score - second_score) >= 5.0:
            return BuilderMatch(top_canon, top_score, top_alias, "fuzzy_high")
        if top_score >= BUILDER_MATCH_REVIEW_THRESHOLD:
            return BuilderMatch(top_canon, top_score, top_alias, "fuzzy_low")
        return BuilderMatch("", top_score, "", "unmatched")
