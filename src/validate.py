"""Validation, category exclusion, running-balance verification, and status routing.

Every rule carries a short docstring explaining which trap it catches so an auditor
or reviewer can trace every routing decision.
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from typing import Optional

from src.models import PaymentRecord

# ---------------------------------------------------------------------------
# Non-builder-payment exclusion rules (Trap: excluded categories & debits)
# ---------------------------------------------------------------------------

_EXCLUSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("salary_transfer", re.compile(r"\bSALARY\s+TRANSFER\b|\bSAL\s+BATCH\b", re.IGNORECASE)),
    ("gst_payment", re.compile(r"\bGST\s+PAYMENT\b|\bCHALLAN\s+NOV\d+\b", re.IGNORECASE)),
    ("tds_payment", re.compile(r"\bTDS\s+PAYMENT\b|\bCHALLAN\s+280\b", re.IGNORECASE)),
    ("office_rent", re.compile(r"\bOFFICE\s+RENT\b", re.IGNORECASE)),
    ("electricity_bill", re.compile(r"\bELECTRICITY\s+BILL\b|\bSAMPLE\s+POWER\b", re.IGNORECASE)),
    ("vendor_payment", re.compile(r"\bVENDOR\s+PAYMENT\b|\bSAMPLE\s+CLOUD\s+HOSTING\b", re.IGNORECASE)),
    ("stationery_vendor", re.compile(r"\bSAMPLE\s+STATIONERS\b", re.IGNORECASE)),
    ("courier_charges", re.compile(r"\bCOURIER\s+CHARGES\b|\bSAMPLE\s+POST\b", re.IGNORECASE)),
    ("bank_charges", re.compile(r"\bNEFT\s+CHARGES\b|\bRTGS\s+CHARGES\b|\bBANK\s+CHARGES\b|\bSERVICE\s+CHARGES\b", re.IGNORECASE)),
    ("insurance_premium", re.compile(r"\bINSURANCE\s+PREMIUM\b|\bSAMPLE\s+INSURANCE\b", re.IGNORECASE)),
    ("cash_deposit", re.compile(r"\bCASH\s+DEPOSIT\b|\bCDP\d+\b", re.IGNORECASE)),
    ("interest_credit", re.compile(r"\bINTEREST\s+CREDIT\b|\bINT\d{5,}\b", re.IGNORECASE)),
    ("own_account_transfer", re.compile(r"\bOWN\s+TRF\b|\bOWN\s+TRANSFER\b", re.IGNORECASE)),
    ("neft_return", re.compile(r"\bNEFT\s+RETURN\b|\bACCOUNT\s+CLOSED\b", re.IGNORECASE)),
    ("outward_clearing_cheque", re.compile(r"\bOUTWARD\s+CLEARING\b", re.IGNORECASE)),
    ("reversal_entry", re.compile(r"^REVERSAL\b|\bREVERSAL\s+[A-Z0-9]{10,}\b", re.IGNORECASE)),
    # Personal UPI transfers (e.g., "UPI/983194893949/JATIN P SAMPLE/PAYMENT")
    # Unanchored and tolerating OCR confusion UPI -> UP1 / UP1I.
    ("personal_upi_non_builder", re.compile(r"\bUP[I1l]+/\d+/.*?\bSAMPLE/PAYMENT\b", re.IGNORECASE)),
]


def classify_exclusion(rec: PaymentRecord) -> Optional[str]:
    """Return an exclusion reason if the row is NOT a builder payment receipt.

    Checks debits, non-builder categories (salary, bills, GST, TDS, rent, vendor,
    courier, insurance, bank charges, cash deposits, interest credits, own transfers,
    NEFT returns, reversals, personal UPIs), and already-marked future promises.
    """
    if rec.exclusion_reason:
        return rec.exclusion_reason

    # Trap 1: Debits / withdrawals in the same table are money OUT, never builder receipts.
    if rec.direction == "debit":
        # Check if a specific category explains the debit even more clearly
        hay = f"{rec.raw_text} {rec.builder_raw}"
        for reason, pat in _EXCLUSION_PATTERNS:
            if pat.search(hay):
                return f"debit_{reason}"
        return "debit_withdrawal"

    hay = f"{rec.raw_text} {rec.builder_raw}".strip()
    for reason, pat in _EXCLUSION_PATTERNS:
        if pat.search(hay):
            return reason

    return None


# ---------------------------------------------------------------------------
# Trap 4: Running balance reconciliation (handles normal & Dr-balance FX accounts)
# ---------------------------------------------------------------------------

def verify_running_balances(
    records: list[PaymentRecord],
    opening_balances: dict[tuple[str, str], tuple[Decimal, bool]],
    tolerance: Decimal = Decimal("0.05"),
) -> list[str]:
    """Verify prev_closing +/- amount == new_closing for every statement group.

    For normal (Cr) accounts:
      credit -> prev + amount == curr
      debit  -> prev - amount == curr
    For overdraft (Dr) accounts (e.g., Crescent Gulf Dubai AED):
      credit -> prev - amount == curr
      debit  -> prev + amount == curr

    Also resolves direction when a row's debit/credit column was ambiguous in OCR.
    Returns a list of human-readable audit messages.
    """
    audit_msgs: list[str] = []
    # Group statement rows preserving exact statement order
    groups: dict[tuple[str, str], list[PaymentRecord]] = defaultdict(list)
    for rec in records:
        if rec.is_statement_source and rec.running_balance is not None:
            groups[(rec.source_file, rec.receiving_account)].append(rec)

    for key, rows in groups.items():
        if key not in opening_balances:
            # Without explicit opening balance, start checking from row 2
            prev_bal: Optional[Decimal] = rows[0].running_balance
            prev_is_dr = rows[0].balance_is_dr
            start_idx = 1
        else:
            prev_bal, prev_is_dr = opening_balances[key]
            start_idx = 0

        mismatches = 0
        for i in range(start_idx, len(rows)):
            r = rows[i]
            curr_bal = r.running_balance
            if curr_bal is None or prev_bal is None:
                prev_bal = curr_bal
                continue

            if r.amount is None:
                # Trap (Test 11 blue stamp): infer hint from balance delta, DO NOT silently auto-accept!
                delta = curr_bal - prev_bal
                implied = -delta if (r.balance_is_dr or prev_is_dr) else delta
                if implied != 0:
                    r.notes = (r.notes + " | " if r.notes else "") + f"balance_implied_amount={abs(implied):.2f}"
                    r.add_flag("amount_missing_check_balance_hint")
                r.add_flag("balance_mismatch")
                mismatches += 1
                prev_bal = curr_bal
                prev_is_dr = r.balance_is_dr
                continue

            is_dr = r.balance_is_dr or prev_is_dr
            # Compute expected balance under credit vs debit
            exp_credit = (prev_bal - r.amount) if is_dr else (prev_bal + r.amount)
            exp_debit = (prev_bal + r.amount) if is_dr else (prev_bal - r.amount)

            if r.direction == "unknown":
                if abs(exp_credit - curr_bal) <= tolerance:
                    r.direction = "credit"
                    r.add_flag("direction_resolved_by_balance")
                elif abs(exp_debit - curr_bal) <= tolerance:
                    r.direction = "debit"
                    r.add_flag("direction_resolved_by_balance")
                else:
                    r.add_flag("balance_mismatch")
                    mismatches += 1
            elif r.direction == "credit":
                if abs(exp_credit - curr_bal) > tolerance:
                    # Check if OCR put a debit in the credit column (or vice versa)
                    if abs(exp_debit - curr_bal) <= tolerance:
                        r.direction = "debit"
                        r.add_flag("direction_corrected_by_balance")
                    else:
                        r.add_flag("balance_mismatch")
                        r.notes = (
                            (r.notes + " | " if r.notes else "")
                            + f"prev={prev_bal:.2f}, amt=+{r.amount:.2f}, exp={exp_credit:.2f}, got={curr_bal:.2f}"
                        )
                        mismatches += 1
            elif r.direction == "debit":
                if abs(exp_debit - curr_bal) > tolerance:
                    if abs(exp_credit - curr_bal) <= tolerance:
                        r.direction = "credit"
                        r.add_flag("direction_corrected_by_balance")
                    else:
                        r.add_flag("balance_mismatch")
                        r.notes = (
                            (r.notes + " | " if r.notes else "")
                            + f"prev={prev_bal:.2f}, amt=-{r.amount:.2f}, exp={exp_debit:.2f}, got={curr_bal:.2f}"
                        )
                        mismatches += 1

            prev_bal = curr_bal
            prev_is_dr = r.balance_is_dr

        if mismatches == 0:
            audit_msgs.append(f"BALANCE_OK {key[0]} ({key[1]}): {len(rows)} rows reconciled")
        else:
            audit_msgs.append(f"BALANCE_FAIL {key[0]} ({key[1]}): {mismatches}/{len(rows)} row mismatches")

    return audit_msgs


# ---------------------------------------------------------------------------
# Trap 5: Document totals & subtotal verification
# ---------------------------------------------------------------------------

def verify_stated_totals(
    records: list[PaymentRecord],
    stated_totals: dict[tuple[str, str], dict[str, Decimal]],
    tolerance: Decimal = Decimal("0.05"),
) -> list[str]:
    """Compare sum of extracted credits/debits against any stated document Total/subtotal.

    Flags rows in any document whose extracted sum differs from the stated total.
    Never mixes currencies (each (source_file, receiving_account) is single-currency).
    """
    audit_msgs: list[str] = []
    by_group: dict[tuple[str, str], list[PaymentRecord]] = defaultdict(list)
    for r in records:
        by_group[(r.source_file, r.receiving_account)].append(r)

    for key, totals in stated_totals.items():
        rows = by_group.get(key, [])
        if not rows:
            continue
        calc_cr = sum((r.amount for r in rows if r.direction == "credit" and r.amount is not None), Decimal("0.00"))
        calc_dr = sum((r.amount for r in rows if r.direction == "debit" and r.amount is not None), Decimal("0.00"))

        if "credit_total" in totals:
            exp_cr = totals["credit_total"]
            if abs(calc_cr - exp_cr) > tolerance:
                msg = f"TOTAL_MISMATCH {key[0]} ({key[1]}) credits: extracted={calc_cr:.2f} vs stated={exp_cr:.2f} (diff={calc_cr - exp_cr:.2f})"
                audit_msgs.append(msg)
                for r in rows:
                    if r.direction == "credit":
                        r.add_flag("document_total_mismatch")
            else:
                audit_msgs.append(f"TOTAL_OK {key[0]} ({key[1]}) credits: {calc_cr:.2f}")

        if "debit_total" in totals:
            exp_dr = totals["debit_total"]
            if abs(calc_dr - exp_dr) > tolerance:
                msg = f"TOTAL_MISMATCH {key[0]} ({key[1]}) debits: extracted={calc_dr:.2f} vs stated={exp_dr:.2f} (diff={calc_dr - exp_dr:.2f})"
                audit_msgs.append(msg)
            else:
                audit_msgs.append(f"TOTAL_OK {key[0]} ({key[1]}) debits: {calc_dr:.2f}")

    return audit_msgs


# ---------------------------------------------------------------------------
# Routing: accepted / review / rejected
# ---------------------------------------------------------------------------

_REVIEW_BLOCKING_FLAGS = {
    "missing_amount",
    "invalid_amount_format",
    "masked_amount_excel_hash",
    "approximate_amount",
    "amount_missing_check_balance_hint",
    "missing_date",
    "invalid_date",
    "relative_date_no_anchor",
    "missing_bank_reference",
    "unmatched_builder",
    "low_confidence_builder_match",
    "payer_not_visible",
    "balance_mismatch",
    "different_receiving_account",
    "cheque_uncleared",
    "unreadable_scan_low_ocr_confidence",
    "blue_stamp_overlay",
    "reversed_on_statement",
    "low_ocr_confidence",
    "irregular_comma_grouping",
    "document_total_mismatch",
    "direction_unknown",
}


def route_record(rec: PaymentRecord) -> str:
    """Assign final status: accepted, review, or rejected.

    Nothing with a review flag, missing field, unmatched builder, or balance mismatch
    is ever auto-accepted into the main Payments sheet.
    """
    # Already rejected by upstream trap/dedupe logic
    if rec.status == "rejected":
        return "rejected"

    # 1. Check category exclusions & debits first -> rejected
    excl = classify_exclusion(rec)
    if excl:
        rec.status = "rejected"
        rec.exclusion_reason = excl
        rec.add_flag(excl)
        return "rejected"

    # 2. Check required fields for accepted builder payment receipt
    if rec.amount is None or rec.amount <= Decimal("0.00"):
        rec.add_flag("missing_amount" if rec.amount is None else "non_positive_amount")
    if not rec.value_date:
        rec.add_flag("missing_date")
    if not rec.bank_reference:
        rec.add_flag("missing_bank_reference")
    if not rec.builder_canonical:
        if "payer_not_visible" not in rec.flags:
            rec.add_flag("unmatched_builder")
    if not rec.receiving_account:
        rec.add_flag("missing_receiving_account")
    if rec.direction != "credit":
        rec.add_flag("direction_unknown")

    # 3. Check confidence floor
    if rec.confidence < 0.65 and "unreadable_scan_low_ocr_confidence" not in rec.flags:
        rec.add_flag("low_ocr_confidence")

    # 4. Any blocking flag routes to review
    if any(f in _REVIEW_BLOCKING_FLAGS for f in rec.flags) or "non_positive_amount" in rec.flags or "missing_receiving_account" in rec.flags:
        rec.status = "review"
        return "review"

    rec.status = "accepted"
    return "accepted"
