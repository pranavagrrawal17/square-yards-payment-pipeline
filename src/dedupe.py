"""Cross-source deduplication, corrections/upserts, supersession, and reversal linking.

Implements Traps 3, 6, 7 and Test 20 reversal detection:
  - Trap 3: Test 04 corrects FAST7652373 from SGD 621,488.34 to SGD 621,578.34.
  - Trap 6: Test 20 (revised Silvermoor) supersedes overlapping entries in Test 10
            (including correcting CMS4431736751 from 19,33,000.00 to 19,42,000.00).
            Test 12's Meridian_stmt_rescan.pdf duplicates Test 09's Meridian statement.
  - Trap 7: Cross-source duplicates across mail bodies and statements (e.g., Test 04
            Sarovanta/Mirovanta/Kestovar/Drivanta in Silvermoor; Test 05 quoted RE:
            mail repeating Test 01; Test 06 internal duplicate; Test 12 body vs scan0042).
  - Reversal: Test 20 reverses Lumivara PLMVN62026121910485 (2,47,000.00).
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from typing import Optional

from src.models import AuditEvent, PaymentRecord, utc_now_iso


def _norm_account(acct: str) -> str:
    """Normalize receiving account names for cross-source dedupe.

    Maps 'Silvermoor Bank' == 'Silvermoor Capital', 'Quayside Bank' == 'Quayside Dotcom',
    'Meridian Bank' == 'Meridian Capital' ONLY within same bank-family comparison when needed.
    Note: Capital vs Consulting vs Dotcom vs Interiors are kept distinct when stated!
    """
    a = re.sub(r"\s+", " ", (acct or "").lower().strip())
    a = a.replace("sample yards ", "")
    return a


def _acct_family(acct: str) -> str:
    """First word of bank account (e.g. 'silvermoor', 'meridian', 'quayside')."""
    a = _norm_account(acct)
    return a.split()[0] if a else ""


def _acct_compatible(a1: str, a2: str) -> bool:
    n1, n2 = _norm_account(a1), _norm_account(a2)
    if not n1 or not n2:
        return True
    if n1 == n2:
        return True
    # Allow matching 'Silvermoor Capital' with 'Silvermoor Bank' when bank brand matches
    f1, f2 = _acct_family(a1), _acct_family(a2)
    if f1 == f2 and ("bank" in n1 or "bank" in n2 or f1 in {"silvermoor", "meridian", "quayside"}):
        # Do NOT merge distinct suffixes like 'capital' vs 'interiors' or 'capital' vs 'consulting'
        s1 = set(n1.split()) & {"capital", "consulting", "dotcom", "interiors", "llc"}
        s2 = set(n2.split()) & {"capital", "consulting", "dotcom", "interiors", "llc"}
        if s1 and s2 and s1 != s2:
            return False
        return True
    return False


def _ref_key(ref: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (ref or "").upper())


def apply_reversals(records: list[PaymentRecord]) -> list[AuditEvent]:
    """Detect statement reversal debits (e.g. Test 20 REVERSAL PLMVN62026121910485 LUMIVARA).

    Routes the original credit to `review` with flag `reversed_on_statement` rather than
    silently deleting it, so an operator confirms the net-zero reversal.
    """
    events: list[AuditEvent] = []
    reversals: dict[str, PaymentRecord] = {}
    for r in records:
        if r.direction == "debit" and re.search(r"\bREVERSAL\b", r.raw_text, re.IGNORECASE):
            rk = _ref_key(r.bank_reference)
            if rk:
                reversals[rk] = r

    for r in records:
        if r.direction == "credit" and r.status != "rejected":
            rk = _ref_key(r.bank_reference)
            if rk in reversals:
                rev = reversals[rk]
                if r.amount == rev.amount:
                    r.add_flag("reversed_on_statement")
                    r.notes = (
                        (r.notes + " | " if r.notes else "")
                        + f"Reversed by debit {rev.bank_reference} ({rev.amount:.2f}) on {rev.value_date} ({rev.source_test})"
                    )
                    events.append(
                        AuditEvent(
                            timestamp=utc_now_iso(),
                            event_type="REVERSAL_LINKED",
                            source_test=r.source_test,
                            source_file=r.source_file,
                            details=f"Credit {r.bank_reference} ({r.amount:.2f} on {r.value_date}) reversed by {rev.source_test} on {rev.value_date}",
                        )
                    )
    return events


def apply_corrections(
    records: list[PaymentRecord],
    corrections: list[dict],
) -> list[AuditEvent]:
    """Trap 3: Apply explicit amount corrections from narrative emails (e.g., Test 04 FAST7652373).

    Upserts by bank_reference, preserves currency (e.g., SGD), updates amount, logs change.
    """
    events: list[AuditEvent] = []
    for corr in corrections:
        ref = _ref_key(corr["bank_reference"])
        old_amt: Optional[Decimal] = corr.get("old_amount")
        new_amt: Decimal = corr["new_amount"]
        corr_src = f"{corr['source_test']}:{corr['source_file']}"
        matched = False
        for r in records:
            if _ref_key(r.bank_reference) == ref and r.status != "rejected":
                prev = r.amount
                r.amount = new_amt
                if corr.get("currency"):
                    r.currency = corr["currency"]
                r.add_flag("amount_corrected_by_later_mail")
                r.add_provenance(f"corrected_by={corr_src} (old={prev}, new={new_amt})")
                r.notes = (
                    (r.notes + " | " if r.notes else "")
                    + f"Corrected from {r.currency} {prev:.2f} to {r.currency} {new_amt:.2f} by {corr['source_test']}"
                )
                matched = True
                events.append(
                    AuditEvent(
                        timestamp=utc_now_iso(),
                        event_type="CORRECTION_APPLIED",
                        source_test=corr["source_test"],
                        source_file=corr["source_file"],
                        details=f"Ref {corr['bank_reference']}: {r.currency} {prev} -> {new_amt} (expected old={old_amt})",
                    )
                )
        if not matched:
            events.append(
                AuditEvent(
                    timestamp=utc_now_iso(),
                    event_type="CORRECTION_UNMATCHED",
                    source_test=corr["source_test"],
                    source_file=corr["source_file"],
                    details=f"Could not find ref {corr['bank_reference']} to apply correction -> {new_amt}",
                )
            )
    return events


def deduplicate_and_supersede(records: list[PaymentRecord]) -> list[AuditEvent]:
    """Handle supersession (Test 20 > Test 10, Test 12 rescan == Test 09) and cross-source dedupe.

    Rules:
      1. First pass (supersession by bank_reference + compatible account):
         If a higher `doc_priority` statement (Test 20 = 30) repeats a ref from an
         earlier statement (Test 10 = 10) — even with a corrected amount — keep Test 20
         as authoritative and reject Test 10's row with reason `superseded_by_revised_statement`.
         Note: Do NOT collapse legitimate split allocations with the same ref & DIFFERENT
         invoice refs or amounts inside the SAME source file (e.g., Test 04 Tulvana INV 118+121,
         Test 07 Kalystra INV 220/221/222, Test 09 Zephrana CMS6345260645 65490+11800).
      2. Second pass (exact duplicate dedupe on (bank_reference, value_date, amount, receiving_account)):
         Prefer statement source over narrative/mail body; prefer accepted/clean row over review;
         prefer earlier test number on tie. Record discarded source in winner's provenance.
    """
    events: list[AuditEvent] = []

    # Active non-rejected candidates (don't dedupe excluded debits/promises against credits)
    active = [r for r in records if r.status != "rejected" and r.direction == "credit" and _ref_key(r.bank_reference)]

    # --- Pass 1: Statement supersession (e.g., Test 20 revised Silvermoor overrides Test 10) ---
    by_ref_credit: dict[str, list[PaymentRecord]] = defaultdict(list)
    for r in active:
        by_ref_credit[_ref_key(r.bank_reference)].append(r)

    for rk, grp in by_ref_credit.items():
        if len(grp) < 2:
            continue
        # Only trigger supersession when two DIFFERENT source files have different doc_priority
        priorities = {r.doc_priority for r in grp}
        if len(priorities) > 1:
            max_p = max(priorities)
            winners = [r for r in grp if r.doc_priority == max_p]
            losers = [r for r in grp if r.doc_priority < max_p]
            for loser in losers:
                # Ensure compatible account & same value_date (or statement override)
                compat_winners = [
                    w for w in winners
                    if _acct_compatible(w.receiving_account, loser.receiving_account)
                    and (not w.value_date or not loser.value_date or w.value_date == loser.value_date)
                ]
                if not compat_winners:
                    continue
                w = compat_winners[0]
                amt_changed = (w.amount is not None and loser.amount is not None and w.amount != loser.amount)
                reason = (
                    f"superseded_by_revised_statement_amount_corrected ({w.source_test}: {loser.amount} -> {w.amount})"
                    if amt_changed
                    else f"superseded_by_revised_statement ({w.source_test})"
                )
                loser.status = "rejected"
                loser.exclusion_reason = reason
                loser.add_flag("superseded_by_revised_statement")
                w.add_provenance(
                    f"supersedes={loser.source_test}:{loser.source_file}#p{loser.page}"
                    + (f" (old_amt={loser.amount})" if amt_changed else "")
                )
                if amt_changed:
                    w.add_flag("supersedes_corrected_amount")
                    w.notes = (
                        (w.notes + " | " if w.notes else "")
                        + f"Authoritative revised amount; supersedes {loser.source_test} ({loser.amount:.2f} -> {w.amount:.2f})"
                    )
                events.append(
                    AuditEvent(
                        timestamp=utc_now_iso(),
                        event_type="SUPERSEDED_AMOUNT_CORRECTED" if amt_changed else "SUPERSEDED",
                        source_test=loser.source_test,
                        source_file=loser.source_file,
                        details=f"Ref {loser.bank_reference} ({loser.amount}) superseded by {w.source_test} ({w.amount})",
                    )
                )

    # --- Pass 2: Cross-source & intra-source duplicate detection ---
    # Recompute active set after supersession
    seen_groups: list[tuple[PaymentRecord, list[PaymentRecord]]] = []

    def _winner_rank(r: PaymentRecord) -> tuple:
        # Higher tuple wins: statement source > narrative/mail; accepted > review; higher confidence; non-rescan
        is_rescan = 0 if "rescan" in r.source_file.lower() else 1
        status_score = 2 if r.status == "accepted" else 1
        has_inv = 1 if r.invoice_refs else 0
        # Prefer statement as source of truth (Trap 2 & Trap 7)
        return (
            1 if r.is_statement_source else 0,
            is_rescan,
            status_score,
            round(r.confidence, 2),
            has_inv,
            -r.page,
        )

    remaining = [r for r in records if r.status != "rejected" and r.direction == "credit" and _ref_key(r.bank_reference)]
    # Group exact matches on (ref, value_date, amount, compatible account, invoice_refs if split)
    buckets: dict[tuple, list[PaymentRecord]] = defaultdict(list)
    for r in remaining:
        amt_key = f"{r.amount:.2f}" if r.amount is not None else "NONE"
        inv_key = ";".join(sorted(r.invoice_refs)) if r.is_split_allocation else ""
        key = (_ref_key(r.bank_reference), r.value_date or "", amt_key, inv_key)
        buckets[key].append(r)

    for key, grp in buckets.items():
        if len(grp) < 2:
            continue
        # Sub-cluster by compatible receiving account (so two different accounts aren't merged)
        clusters: list[list[PaymentRecord]] = []
        for r in grp:
            placed = False
            for cl in clusters:
                if _acct_compatible(r.receiving_account, cl[0].receiving_account):
                    cl.append(r)
                    placed = True
                    break
            if not placed:
                clusters.append([r])

        for cl in clusters:
            if len(cl) < 2:
                continue
            cl_sorted = sorted(cl, key=_winner_rank, reverse=True)
            winner = cl_sorted[0]
            for dup in cl_sorted[1:]:
                # If duplicate is from a DIFFERENT file/source, mark duplicate_cross_source
                same_file = (dup.source_file == winner.source_file and dup.page == winner.page)
                reason = "duplicate_within_same_source" if same_file else f"duplicate_of_{winner.source_test}_{winner.source_file}"
                dup.status = "rejected"
                dup.exclusion_reason = reason
                dup.add_flag("duplicate_entry")
                # Preserve invoice_refs from mail body if statement didn't carry them
                for inv in dup.invoice_refs:
                    if inv not in winner.invoice_refs:
                        winner.invoice_refs.append(inv)
                winner.add_provenance(f"also_seen_in={dup.source_test}:{dup.source_file}#p{dup.page}")
                events.append(
                    AuditEvent(
                        timestamp=utc_now_iso(),
                        event_type="DUPLICATE_REMOVED",
                        source_test=dup.source_test,
                        source_file=dup.source_file,
                        details=f"Ref {dup.bank_reference} ({dup.amount} on {dup.value_date}) deduped against {winner.source_test}:{winner.source_file}",
                    )
                )

    return events
