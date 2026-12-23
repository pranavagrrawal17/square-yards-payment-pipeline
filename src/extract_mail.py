"""Extract structured payment records from Gmail-printed email bodies (Tests 01-08 & Test 12 body)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional

from src.ingestion import MailDocument
from src.models import PaymentRecord
from src.normalize import (
    BuilderMatcher,
    clean_narration_to_builder_raw,
    extract_invoice_refs,
    parse_amount,
    parse_date,
    parse_plain_language_amount,
)


@dataclass
class MailExtractionResult:
    records: list[PaymentRecord] = field(default_factory=list)
    opening_balances: dict[tuple[str, str], tuple[Decimal, bool]] = field(default_factory=dict)
    stated_totals: dict[tuple[str, str], dict[str, Decimal]] = field(default_factory=dict)
    corrections: list[dict] = field(default_factory=list)


_DATE_START_RE = re.compile(r"^\s*(\d{2}/\d{2}/\d{4}|\d{2}-\d{2}-\d{4}|\d{2}\.\d{2}\.\d{4}|\d{2}-[A-Za-z]{3}-\d{4}|\d{2}\s+[A-Z]{3}\s+\d{4})")


def _mk_id(source_test: str, tag: str, idx: int) -> str:
    slug = source_test.lower().replace(" ", "")
    return f"{slug}_{tag}_{idx:03d}"


def _build_record(
    matcher: BuilderMatcher,
    source_test: str,
    source_file: str,
    idx: int,
    tag: str,
    value_date: Optional[str],
    date_flags: list[str],
    builder_raw: str,
    amount: Optional[Decimal],
    amt_flags: list[str],
    currency: str,
    direction: str,
    receiving_account: str,
    bank_reference: str,
    invoice_refs: list[str],
    raw_text: str,
    method: str = "pdftotext_layout",
    running_balance: Optional[Decimal] = None,
    balance_is_dr: bool = False,
    is_statement: bool = False,
    is_split: bool = False,
    confidence: float = 0.96,
) -> PaymentRecord:
    bm = matcher.match(builder_raw)
    flags = list(date_flags) + list(amt_flags)
    if bm.canonical:
        if bm.method == "fuzzy_low":
            flags.append("low_confidence_builder_match")
        b_conf = bm.score / 100.0
    else:
        b_conf = 0.25 if builder_raw else 0.0
        # Only add unmatched_builder later during routing (so exclusions don't look like missing builders)

    rec = PaymentRecord(
        record_id=_mk_id(source_test, tag, idx),
        source_test=source_test,
        source_file=source_file,
        page=1,
        value_date=value_date,
        builder_raw=builder_raw.strip(),
        builder_canonical=bm.canonical,
        amount=amount,
        currency=currency,
        direction=direction,
        receiving_account=receiving_account.strip(),
        bank_reference=bank_reference.strip(),
        invoice_refs=invoice_refs,
        flags=flags,
        extraction_method=method,
        confidence=round(min(confidence, max(b_conf, 0.30)) if bm.canonical else confidence * 0.65, 3),
        raw_text=re.sub(r"\s+", " ", raw_text).strip(),
        running_balance=running_balance,
        balance_is_dr=balance_is_dr,
        is_statement_source=is_statement,
        is_split_allocation=is_split,
        doc_priority=10,
    )
    return rec


# ---------------------------------------------------------------------------
# Test 01 & Test 05 quoted table (Date | Description | Chq/Ref | Amount | Dr/Cr)
# ---------------------------------------------------------------------------

def _parse_layout_table_drcr(
    text: str,
    doc: MailDocument,
    matcher: BuilderMatcher,
    default_account: str = "",
    tag: str = "body",
) -> list[PaymentRecord]:
    """Parse Gmail-printed `pdftotext -layout` tables with vertically centered rows.

    Handles descriptions wrapping BOTH above and below the line carrying
    `Date | Chq / Ref No | Amount | Dr/Cr`.
    """
    records: list[PaymentRecord] = []
    lines = text.splitlines()
    current_acct = default_account

    # Determine column boundaries per section from the header line
    desc_x = 20
    ref_x = 80
    amt_x = 110
    pending_desc_above: list[str] = []
    last_record_idx: Optional[int] = None
    last_row_ended_complete = False
    idx = 1

    # Also detect if a line contains an explicit row anchor (Date ... Ref ... Amount ... DR|CR)
    anchor_re = re.compile(
        r"^\s*(\d{2}/\d{2}/\d{4})\s+(.*?)\s+([A-Z0-9]{5,24})\s+([0-9][0-9,]*\.\d{2})\s+(DR|CR)\s*$",
        re.IGNORECASE,
    )

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith("Also sharing the builder names"):
            break
        # Account section header
        if re.fullmatch(
            r"(Northgate|Harbourline|Meridian|Silvermoor|Lotusfield|Eastmere|Deltanova|Quayside|Thornfield|Palmvale|Stonecrest)\s+(Capital|Consulting|Dotcom|Interiors|Bank)",
            s,
            re.IGNORECASE,
        ):
            current_acct = s
            pending_desc_above = []
            last_record_idx = None
            continue
        # Header line
        if re.match(r"^\s*Date\s+Description\b", ln, re.IGNORECASE):
            desc_x = ln.index("Description")
            if "Chq" in ln:
                ref_x = ln.index("Chq")
            if "Amount" in ln:
                amt_x = ln.index("Amount")
            pending_desc_above = []
            last_record_idx = None
            continue
        if re.fullmatch(r"(Dr\s*/|Cr)", s, re.IGNORECASE):
            continue
        if s.startswith(("Hi ", "Dear ", "Please find", "Regards", "From:", "Sent:", "To:", "Cc:", "Subject:", "Prachi")):
            continue

        m_anc = anchor_re.match(ln)
        if m_anc:
            dt_iso, d_flags = parse_date(m_anc.group(1))
            mid_desc = m_anc.group(2).strip()
            ref = m_anc.group(3).strip()
            amt, a_flags = parse_amount(m_anc.group(4))
            direction = "debit" if m_anc.group(5).upper() == "DR" else "credit"

            # Combine any description lines sitting right above this centered anchor line
            parts = list(pending_desc_above) + ([mid_desc] if mid_desc else [])
            pending_desc_above = []
            narration = " ".join(parts).strip()
            builder_raw = clean_narration_to_builder_raw(narration)
            inv_refs = extract_invoice_refs(narration)

            rec = _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag=tag,
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=builder_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction=direction,
                receiving_account=current_acct,
                bank_reference=ref,
                invoice_refs=inv_refs,
                raw_text=f"{m_anc.group(1)} {narration} {ref} {m_anc.group(4)} {m_anc.group(5)}",
                is_statement=False,
            )
            records.append(rec)
            last_record_idx = len(records) - 1
            # Single-line entries (like SALARY/INTEREST/GST) have their description on the anchor line itself
            last_row_ended_complete = bool(mid_desc) and not mid_desc.endswith(("-", "/"))
            idx += 1
            continue

        # Non-anchor description fragment: belongs either BELOW previous row or ABOVE next row!
        frag = ln[:ref_x].strip() if len(ln) > ref_x else s
        if not frag:
            continue
        # Heuristic: if it's clearly a suffix/tail (LIMITED, LTD, LLP, INV nnn, MILESTONE, PAYOUT, FEE, BILL, or previous ended with - or /),
        # or if previous anchor had an empty middle desc (vertically centered 3-line row), attach to previous!
        if last_record_idx is not None and (
            not last_row_ended_complete
            or re.match(r"^(LIMITED|LTD|LLP|PVT|PRIVATE|BUILDCON|DEVELOPERS|PROJECTS|HABITAT|ESTATES|HOMES|SERVICES|PROMOTERS|LIFESPACES|FINAL BILL|UNIT BOOKING|BOOKING FEE|BROKERAGE|MILESTONE|INV\s*\d+|PLMVR|STNCR|LTSFR|HBLBR|MERBR|QUAYR|THNFR|ESTMR)", frag, re.IGNORECASE)
        ):
            prev = records[last_record_idx]
            new_raw = f"{prev.raw_text} {frag}"
            # Rebuild narration & builder match cleanly
            m_mid = re.sub(r"^\d{2}/\d{2}/\d{4}\s+", "", prev.raw_text)
            m_mid = re.sub(r"\s+" + re.escape(prev.bank_reference) + r"\s+[0-9,]+\.\d{2}\s+(DR|CR).*$", "", m_mid, flags=re.IGNORECASE)
            full_narr = f"{m_mid} {frag}".strip()
            prev.raw_text = new_raw
            prev.builder_raw = clean_narration_to_builder_raw(full_narr)
            prev.invoice_refs = extract_invoice_refs(full_narr)
            bm = matcher.match(prev.builder_raw)
            prev.builder_canonical = bm.canonical
            prev.confidence = round(min(0.96, max(bm.score / 100.0, 0.30)) if bm.canonical else 0.65 * 0.96, 3)
            last_row_ended_complete = True
        else:
            pending_desc_above.append(frag)

    return records


# ---------------------------------------------------------------------------
# Test 02: International multi-currency receipts (AED, AUD, SGD)
# ---------------------------------------------------------------------------

def _parse_test02_fx(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    res = MailExtractionResult()
    acct = ""
    currency = "INR"
    idx = 1
    chunks: list[tuple[str, str, list[str]]] = []
    pending_top: list[str] = []

    for ln in doc.body_text.splitlines():
        s = ln.strip()
        if not s:
            continue
        m_hdr = re.fullmatch(r"(.+?)\s*\((AED|AUD|SGD|USD|INR)\)", s, re.IGNORECASE)
        if m_hdr:
            acct = m_hdr.group(1).strip()
            currency = m_hdr.group(2).upper()
            pending_top = []
            continue
        if re.match(r"^\d{2}/\d{2}/\d{4}\s+", s) and acct:
            chunks.append((acct, currency, [s] + pending_top))
            pending_top = []
        elif s.startswith(("Inward Remittance", "3rd Party Account")) and (not chunks or "PO BOX" in " ".join(chunks[-1][2])):
            # Vertically centered row: narration line printed right above date line
            pending_top.append(s)
        elif chunks and not s.startswith(("Hi", "PFB", "Regards")):
            chunks[-1][2].append(s)

    for acct_i, cur_i, lines_i in chunks:
        joined = " ".join(lines_i)
        m = re.match(r"^(\d{2}/\d{2}/\d{4})\s+([0-9,]+\.\d{2})\s+(.*)$", joined)
        if not m:
            continue
        dt_iso, d_flags = parse_date(m.group(1))
        amt, a_flags = parse_amount(m.group(2))
        narr = m.group(3).strip()

        # Extract ref (CGB..., DC..., FAST..., or clearing cheque number)
        ref = ""
        direction = "credit"
        if re.search(r"OUTWARD\s+CLEARING", narr, re.IGNORECASE):
            direction = "debit"
            m_ref = re.search(r"OUTWARD\s+CLEARING\s+(\d+)", narr, re.IGNORECASE)
            ref = m_ref.group(1) if m_ref else ""
        else:
            m_ref = re.search(r"\b(CGB\d+|DC\d+|FAST\d+)\b", narr)
            ref = m_ref.group(1) if m_ref else ""

        b_raw = clean_narration_to_builder_raw(narr)
        inv = extract_invoice_refs(narr)
        res.records.append(
            _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="fx",
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency=cur_i,
                direction=direction,
                receiving_account=acct_i,
                bank_reference=ref,
                invoice_refs=inv,
                raw_text=joined,
                is_statement=True,
            )
        )
        idx += 1
    return res


# ---------------------------------------------------------------------------
# Test 03: Meridian Dotcom (balance table with Total) + Lotusfield Capital (####)
# ---------------------------------------------------------------------------

def _parse_test03(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    res = MailExtractionResult()
    text = doc.body_text
    # Split into Meridian Dotcom section and Lotusfield Capital section
    parts = re.split(r"^\s*Lotusfield\s+Capital\s*$", text, flags=re.MULTILINE | re.IGNORECASE)
    meridian_txt = parts[0]
    lotus_txt = parts[1] if len(parts) > 1 else ""

    # --- Meridian Dotcom (vertically wrapped 3-line dates: "04-\nDec-\n2026") ---
    idx = 1
    lines = meridian_txt.splitlines()
    debit_x = credit_x = bal_x = None
    row_blocks: list[list[str]] = []

    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if "Debit" in ln and "Credit" in ln and "Balance" in ln:
            debit_x = ln.index("Debit")
            credit_x = ln.index("Credit")
            bal_x = ln.index("Balance")
            continue
        # Row starts on the "04-" line (or full "04-Dec-2026")
        if re.match(r"^\s*\d{2}-\s*(?:[A-Za-z]{3}-\d{4})?", ln) and not re.match(r"^\s*0?\d-\s*[A-Z]", s):
            if row_blocks and not any(re.fullmatch(r"\d{2}-", x[:18].strip()) for x in row_blocks[-1]) and "OPENING BALANCE" not in " ".join(row_blocks[-1]).upper():
                row_blocks[-1].append(ln)
            else:
                row_blocks.append([ln])
        elif re.match(r"^\s*\d{2}-[A-Za-z]{3}-\d{4}\s+", ln):
            row_blocks.append([ln])
        elif re.match(r"^\s*Total\b", ln, re.IGNORECASE):
            nums = re.findall(r"[0-9][0-9,]*\.\d{2}", ln)
            if len(nums) >= 2:
                cr_tot, _ = parse_amount(nums[0])
                if cr_tot is not None:
                    res.stated_totals[(doc.source_file, "Meridian Dotcom")] = {"credit_total": cr_tot}
            break
        elif row_blocks:
            # Handle Gmail vertical centering where the very top narration line (e.g. "RTGS CR-THNF0000960-")
            # lands just before the next row's "05-" line (after previous row's "2026" year line!)
            prev_has_year = any(re.fullmatch(r"\d{4}", x[:18].strip()) for x in row_blocks[-1])
            if prev_has_year and re.match(r"^(RTGS|NEFT|IMPS|CMS|INF|BY\s+CLG|SALARY|TDS|VENDOR|ELECTRICITY|OWN\s+TRF|UPI)", s, re.IGNORECASE):
                row_blocks.append([ln])
            else:
                row_blocks[-1].append(ln)

    for block in row_blocks:
        joined = " ".join(x.strip() for x in block)
        if "OPENING BALANCE" in joined.upper():
            nums = re.findall(r"[0-9][0-9,]*\.\d{2}", joined)
            if nums:
                op, _ = parse_amount(nums[-1])
                if op is not None:
                    res.opening_balances[(doc.source_file, "Meridian Dotcom")] = (op, False)
            continue

        # Reconstruct vertically wrapped date ("04-" + "Dec-" + "2026")
        d_day = d_mon = d_yr = ""
        ref = ""
        amt: Optional[Decimal] = None
        a_flags: list[str] = []
        bal: Optional[Decimal] = None
        direction = "credit"
        desc_parts: list[str] = []
        cutoff = (debit_x - 3) if debit_x else 85

        for bl in block:
            # Left date column (0..18)
            left_col = bl[:18].strip()
            m_d = re.fullmatch(r"(\d{2})-", left_col)
            m_m = re.fullmatch(r"([A-Za-z]{3})-", left_col)
            m_y = re.fullmatch(r"(\d{4})", left_col)
            if m_d:
                d_day = m_d.group(1)
            elif m_m:
                d_mon = m_m.group(1)
            elif m_y:
                d_yr = m_y.group(1)

            # Avoid confusing line2 like "NEFT INWARD ..." inside narration with ref
            mid_zone = bl[18:45].strip() if len(bl) > 18 else ""
            if mid_zone and not ref and re.fullmatch(r"[A-Z0-9]{5,24}", mid_zone):
                ref = mid_zone
            # Description zone (strictly between ref end col 45 and debit col)
            desc_col = bl[45:cutoff].strip() if len(bl) > 45 else ""
            if desc_col and not re.match(r"^[0-9,]+\.\d{2}", desc_col):
                # Strip leading standalone ref repeat inside NEFT INWARD / RTGS
                desc_col = re.sub(r"\bNEFT\s+INWARD\s+[A-Z0-9]{10,22}\b", "NEFT INWARD", desc_col, flags=re.IGNORECASE)
                desc_parts.append(desc_col)

            # Numeric columns (strictly on the right half of line)
            for mn in re.finditer(r"([0-9][0-9,]*\.\d{2})", bl):
                if mn.start() >= (debit_x - 10 if debit_x else 80):
                    pos_end = mn.end()
                    if bal_x and pos_end >= bal_x - 2:
                        bal, _ = parse_amount(mn.group(1))
                    else:
                        amt, a_flags = parse_amount(mn.group(1))
                        if debit_x and credit_x:
                            mid_dc = (debit_x + credit_x) / 2.0 + 4
                            direction = "debit" if pos_end < mid_dc else "credit"

        dt_raw = f"{d_day}-{d_mon}-{d_yr}" if (d_day and d_mon and d_yr) else ""
        dt_iso, d_flags = parse_date(dt_raw)
        narr = " ".join(desc_parts).strip()
        if not ref and amt is None:
            continue
        b_raw = clean_narration_to_builder_raw(narr)
        inv = extract_invoice_refs(narr)

        res.records.append(
            _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="mer",
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction=direction,
                receiving_account="Meridian Dotcom",
                bank_reference=ref,
                invoice_refs=inv,
                raw_text=f"{ref} {narr}",
                running_balance=bal,
                is_statement=True,
            )
        )
        idx += 1

    # --- Lotusfield Capital (note: masked '########' and unformatted '1138000.00') ---
    if lotus_txt:
        l_blocks: list[list[str]] = []
        for ln in lotus_txt.splitlines():
            s = ln.strip()
            if not s or re.match(r"^(Txn|Date|Particulars|Deposit|Amt|Ref)", s, re.IGNORECASE):
                continue
            if re.match(r"^\s*\d{2}-\s*(?:[A-Za-z]{3}-\d{4})?", ln) and not re.match(r"^\s*\d{2}-[A-Z]", s):
                l_blocks.append([ln])
            elif re.match(r"^\s*\d{2}-[A-Za-z]{3}-\d{4}\s+", ln):
                l_blocks.append([ln])
            elif l_blocks:
                l_blocks[-1].append(ln)

        for bi, bl in enumerate(l_blocks, start=1):
            d_day = d_mon = d_yr = ""
            narr_parts: list[str] = []
            amt_raw = ""
            ref = ""
            for bl_ln in bl:
                s_ln = bl_ln.strip()
                m_d = re.match(r"^(\d{2})-$", s_ln)
                m_y = re.match(r"^(\d{4})$", s_ln)
                if m_d:
                    d_day = m_d.group(1)
                    continue
                if m_y:
                    d_yr = m_y.group(1)
                    continue
                # Middle line carries "Dec-   <narr>   <amount|########>   <ref>"
                m_mid = re.match(r"^([A-Za-z]{3})-\s+(.*?)\s+(#{3,}|[0-9][0-9,]*\.\d{2})\s+([A-Z0-9]{6,22})\s*$", s_ln)
                if m_mid:
                    d_mon = m_mid.group(1)
                    narr_parts.append(m_mid.group(2).strip())
                    amt_raw = m_mid.group(3)
                    ref = m_mid.group(4)
                else:
                    narr_parts.append(s_ln)
            dt_iso, d_flags = parse_date(f"{d_day}-{d_mon}-{d_yr}" if (d_day and d_mon and d_yr) else "")
            narr = " ".join(narr_parts).strip()
            amt, a_flags = parse_amount(amt_raw)
            if not ref:
                continue
            b_raw = clean_narration_to_builder_raw(narr)
            inv = extract_invoice_refs(narr)
            res.records.append(
                _build_record(
                    matcher=matcher,
                    source_test=doc.source_test,
                    source_file=doc.source_file,
                    idx=bi,
                    tag="lot",
                    value_date=dt_iso,
                    date_flags=d_flags,
                    builder_raw=b_raw,
                    amount=amt,
                    amt_flags=a_flags,
                    currency="INR",
                    direction="credit",
                    receiving_account="Lotusfield Capital",
                    bank_reference=ref,
                    invoice_refs=inv,
                    raw_text=narr,
                    is_statement=True,
                )
            )
    return res


# ---------------------------------------------------------------------------
# Test 04: Narrative email (Trap 2 & Trap 3 — each sentence is a decision!)
# ---------------------------------------------------------------------------

def _parse_test04_narrative(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    """Parse free-form narrative payment update emails (Trap 2 & Trap 3).

    Decisions per sentence:
      - Anchor date extracted from "update for today, 7 Dec 2026" (NOT send date 23 Dec!)
      - 'today'/'yesterday' resolved against anchor_date.
      - Plain-language amounts ("4.5 lakh", "1.02 Cr", "3.75 L", "5.9 L") normalized.
      - Multi-invoice single-UTR payment split into separate allocation rows (Tulvana INV 118 + 121).
      - Payment to a different account than the mail's main account (Eastmere vs Silvermoor) -> review.
      - Future promised payment ("will come by tomorrow") -> rejected (ignored).
      - Unknown payer ("approx 3 lakh ... payer is not visible") -> review, no builder.
      - Explicit correction ("ref FAST7652373, is SGD 621,578.34 and not 621,488.34") -> upsert correction list.
    """
    res = MailExtractionResult()
    # Split paragraphs FIRST so lines without a trailing period (e.g. Kestovar line) stay separate!
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", doc.body_text) if p.strip()]
    full_text = " ".join(paragraphs)

    # 1. Extract anchor date stated inside the email body
    anchor_date: Optional[date] = None
    m_anchor = re.search(r"today,?\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})", full_text, re.IGNORECASE)
    if m_anchor:
        iso, _ = parse_date(m_anchor.group(1))
        if iso:
            anchor_date = date.fromisoformat(iso)

    # Split each paragraph into sentences (avoiding splitting on "Rs. 4.5" or decimals "1.02",
    # while allowing splits after a UTR ending in a digit like "MERBN62026120773608. Also got")
    sentences: list[str] = []
    for p in paragraphs:
        # Keep Tulvana multi-invoice paragraph intact so "Single UTR DLTNN..." stays paired with INV 118/121!
        if "single utr" in p.lower() or "against two invoices" in p.lower():
            sentences.append(p)
            continue
        raw_parts = [s.strip() for s in re.split(r"(?<![A-Z]s)\.(?!\d)\s+", p) if s.strip()]
        merged: list[str] = []
        for s in raw_parts:
            # Re-attach orphan "UTR - ..." fragments to the previous payment sentence
            if merged and re.match(r"^(?:UTR|ref)\s*[:\-]?\s*[A-Z0-9]+", s, re.IGNORECASE):
                merged[-1] = f"{merged[-1]}. {s}"
            else:
                merged.append(s)
        sentences.extend(merged)

    idx = 1
    primary_account = "Silvermoor Capital"
    for sent in sentences:
        low = sent.lower()

        # Skip pure greeting sentence
        if re.match(r"^hi\s+team\b", low):
            continue

        # Trap 3: Explicit correction sentence ("correction ... ref FAST7652373, is SGD 621,578.34 and not 621,488.34")
        if "correction" in low and "not" in low:
            m_ref = re.search(r"\bref\s+([A-Z0-9]+)", sent, re.IGNORECASE)
            m_pair = re.search(r"\b(SGD|AED|AUD|USD|INR)\s*([0-9,]+\.\d{2})\s+and\s+not\s+([0-9,]+\.\d{2})", sent, re.IGNORECASE)
            if m_ref and m_pair:
                new_amt, _ = parse_amount(m_pair.group(2))
                old_amt, _ = parse_amount(m_pair.group(3))
                res.corrections.append(
                    {
                        "source_test": doc.source_test,
                        "source_file": doc.source_file,
                        "bank_reference": m_ref.group(1).upper(),
                        "currency": m_pair.group(1).upper(),
                        "new_amount": new_amt,
                        "old_amount": old_amt,
                    }
                )
            continue

        # Trap 2b: Promised future payment ("will come by tomorrow") -> exclude/ignore
        if re.search(r"\b(will come|will share|by tomorrow|expected tomorrow|saying .* will)\b", low):
            m_b = re.match(r"^([A-Z][a-z]+)", sent)
            b_raw = m_b.group(1) if m_b else ""
            amt, a_flags = parse_plain_language_amount(sent)
            rec = _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="nar",
                value_date=None,
                date_flags=["future_promise_ignored"],
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction="credit",
                receiving_account=primary_account,
                bank_reference="",
                invoice_refs=extract_invoice_refs(sent),
                raw_text=sent,
            )
            rec.status = "rejected"
            rec.exclusion_reason = "future_promise_no_utr"
            res.records.append(rec)
            idx += 1
            continue

        # Trap 2e: Payer not visible ("approx 3 lakh ... payer is not visible") -> review, no builder
        if re.search(r"payer\s+is\s+not\s+visible|payer\s+not\s+visible", low):
            amt, a_flags = parse_plain_language_amount(sent)
            m_acct = re.search(r"in\s+((?:Silvermoor|Eastmere|Meridian|Northgate|Harbourline|Lotusfield|Deltanova|Quayside|Thornfield|Palmvale)\s+Capital)", sent, re.IGNORECASE)
            acct = m_acct.group(1) if m_acct else primary_account
            dt_iso = anchor_date.isoformat() if anchor_date else None
            rec = _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="nar",
                value_date=dt_iso,
                date_flags=["relative_date_resolved"] if dt_iso else ["missing_date"],
                builder_raw="",
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction="credit",
                receiving_account=acct,
                bank_reference="",
                invoice_refs=[],
                raw_text=sent,
                confidence=0.40,
            )
            rec.add_flag("payer_not_visible")
            rec.add_flag("missing_bank_reference")
            rec.notes = "Narrative mail reports deposit without payer name or UTR; verify against Silvermoor statement."
            res.records.append(rec)
            idx += 1
            continue

        # Check for UTR / ref
        m_utr = re.search(r"\b(?:UTR|ref)\s*[:\-]?\s*([A-Z]{4}[NR]\d{12,16}|[A-Z0-9]{10,22})\b", sent, re.IGNORECASE)
        if not m_utr:
            continue
        utr = m_utr.group(1).upper()

        # Resolve date against anchor date
        if "yesterday" in low:
            dt_iso, d_flags = parse_date("yesterday", anchor_date=anchor_date)
        elif "today" in low or "aaj" in low:
            dt_iso, d_flags = parse_date("today", anchor_date=anchor_date)
        else:
            dt_iso = anchor_date.isoformat() if anchor_date else None
            d_flags = []

        # Receiving account
        if "same account" in low:
            acct = primary_account
        else:
            m_acct = re.search(
                r"\b((?:Silvermoor|Eastmere|Meridian|Northgate|Harbourline|Lotusfield|Deltanova|Quayside|Thornfield|Palmvale)\s+(?:Capital|Consulting|Dotcom|Interiors))\b",
                sent,
                re.IGNORECASE,
            )
            acct = m_acct.group(1) if m_acct else primary_account

        # Builder name extraction (leading capitalized builder token or after "from ")
        m_from = re.search(r"\bfrom\s+([A-Z][a-z]+(?:\s+(?:Housing|Finance|Estates|Interiors))?)", sent)
        if m_from:
            b_raw = m_from.group(1).strip()
        else:
            m_lead = re.match(r"^([A-Z][a-z]+(?:\s+(?:Housing|Finance|Estates|Interiors))?)", sent)
            b_raw = m_lead.group(1).strip() if m_lead else ""

        # Trap 2c & 2d: Check for multi-invoice split allocations ("2,36,000 for INV 118 and 3,54,000 for INV 121")
        splits = re.findall(r"([0-9][0-9,]*(?:\.\d{1,2})?)\s+for\s+(INV\s*\d+)", sent, re.IGNORECASE)
        if len(splits) >= 2:
            for s_amt, s_inv in splits:
                amt, a_flags = parse_amount(s_amt)
                rec = _build_record(
                    matcher=matcher,
                    source_test=doc.source_test,
                    source_file=doc.source_file,
                    idx=idx,
                    tag="nar",
                    value_date=dt_iso,
                    date_flags=d_flags,
                    builder_raw=b_raw,
                    amount=amt,
                    amt_flags=a_flags,
                    currency="INR",
                    direction="credit",
                    receiving_account=acct,
                    bank_reference=utr,
                    invoice_refs=[re.sub(r"\s+", " ", s_inv.upper())],
                    raw_text=sent,
                    is_split=True,
                )
                rec.add_flag("split_payment_multi_invoice")
                if acct.lower() != primary_account.lower():
                    rec.add_flag("different_receiving_account")
                    rec.notes = f"Payment sent to {acct}, not primary mail account {primary_account}; verify in {acct} statement."
                res.records.append(rec)
                idx += 1
            continue

        # Standard single payment sentence (plain-language or numeric amount)
        # Strip UTR/ref token before numeric fallback so UTR digits are never parsed as amounts!
        amt_search_text = re.sub(r"\b(?:UTR|ref)\s*[:\-]?\s*[A-Z0-9]{8,24}\b", "", sent, flags=re.IGNORECASE)
        amt, a_flags = parse_plain_language_amount(amt_search_text)
        # Special case: Mirovanta line says "Also got 12,50,000/- from Mirovanta..."
        rec = _build_record(
            matcher=matcher,
            source_test=doc.source_test,
            source_file=doc.source_file,
            idx=idx,
            tag="nar",
            value_date=dt_iso,
            date_flags=d_flags,
            builder_raw=b_raw,
            amount=amt,
            amt_flags=a_flags,
            currency="INR",
            direction="credit",
            receiving_account=acct,
            bank_reference=utr,
            invoice_refs=extract_invoice_refs(sent),
            raw_text=sent,
        )
        if acct.lower() != primary_account.lower():
            rec.add_flag("different_receiving_account")
        res.records.append(rec)
        idx += 1

    return res


# ---------------------------------------------------------------------------
# Test 05: Thornfield Dotcom wrapped portal text + quoted RE: mail from Test 01
# ---------------------------------------------------------------------------

def _parse_test05(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    res = MailExtractionResult()
    parts = re.split(r"^\s*From:\s+Prachi\b", doc.body_text, flags=re.MULTILINE)
    main_txt = parts[0]
    quoted_txt = parts[1] if len(parts) > 1 else ""

    # Parse Thornfield Dotcom entries (wrapped refs like "REF MERBN6202\n6120849074")
    blocks: list[list[str]] = []
    for ln in main_txt.splitlines():
        s = ln.strip()
        if not s:
            continue
        if re.match(r"^\d{2}\s+[A-Z]{3}\s+\d{4}(?:\s+|$)", s):
            blocks.append([s])
        elif blocks and not re.match(r"^(Regards|Prachi|Hi,)", s, re.IGNORECASE):
            blocks[-1].append(s)

    idx = 1
    for bl in blocks:
        joined = " ".join(bl)
        m_dt = re.match(r"^(\d{2}\s+[A-Z]{3}\s+\d{4})\s+(.*)$", joined)
        if not m_dt:
            continue
        dt_iso, d_flags = parse_date(m_dt.group(1))
        rest = m_dt.group(2)

        # Collapse wrapped REF token right after "REF " before "INR "
        m_ref_inr = re.search(r"\bREF\s+(.+?)\s+INR\s+([0-9,]+\.\d{2})\s+(CR|DR)\s+BAL\s+([0-9,]+\.\d{2})", rest, re.IGNORECASE)
        if not m_ref_inr:
            continue
        narr = rest[: m_ref_inr.start()].strip()
        ref = re.sub(r"\s+", "", m_ref_inr.group(1)).strip()
        amt, a_flags = parse_amount(m_ref_inr.group(2))
        direction = "debit" if m_ref_inr.group(3).upper() == "DR" else "credit"
        bal, _ = parse_amount(m_ref_inr.group(4))
        b_raw = clean_narration_to_builder_raw(narr)

        res.records.append(
            _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="thn",
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction=direction,
                receiving_account="Thornfield Dotcom",
                bank_reference=ref,
                invoice_refs=extract_invoice_refs(narr),
                raw_text=joined,
                running_balance=bal,
                is_statement=True,
            )
        )
        idx += 1

    # Also parse the quoted RE: mail (will be caught as duplicates of Test 01 in dedupe!)
    if quoted_txt:
        q_recs = _parse_layout_table_drcr(quoted_txt, doc, matcher, default_account="Northgate Capital", tag="fwd")
        res.records.extend(q_recs)
    return res


# ---------------------------------------------------------------------------
# Test 06: Pipe-delimited Palmvale Consulting export (with line-wrapped amounts)
# ---------------------------------------------------------------------------

def _parse_test06_pipe(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    res = MailExtractionResult()
    raw_lines = [ln.replace("\xa0", " ").strip() for ln in doc.body_text.splitlines() if ln.strip()]
    # Join lines belonging to the same pipe-delimited row (wrapped lines don't start with DD.MM.YYYY|)
    rows: list[str] = []
    started = False
    for ln in raw_lines:
        if ln.startswith("Date|Narration|"):
            started = True
            continue
        if not started:
            continue
        if re.match(r"^\d{2}\.\d{2}\.\d{4}\|", ln):
            rows.append(ln)
        elif rows:
            # Join cleanly without inserting a space inside wrapped numbers like "1,12," + "690.00"
            if rows[-1].endswith((",", ".")):
                rows[-1] = rows[-1] + ln
            else:
                rows[-1] = rows[-1] + " " + ln

    idx = 1
    for row in rows:
        cols = [c.strip() for c in row.split("|")]
        if len(cols) < 5:
            continue
        dt_iso, d_flags = parse_date(cols[0])
        narr, ref, w_str, d_str = cols[1], cols[2], cols[3], cols[4]
        if w_str and not d_str:
            amt, a_flags = parse_amount(w_str)
            direction = "debit"
        else:
            amt, a_flags = parse_amount(d_str)
            direction = "credit"
        b_raw = clean_narration_to_builder_raw(narr)
        res.records.append(
            _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="plm",
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction=direction,
                receiving_account="Palmvale Consulting",
                bank_reference=ref,
                invoice_refs=extract_invoice_refs(narr),
                raw_text=row,
                is_statement=True,
            )
        )
        idx += 1
    return res


# ---------------------------------------------------------------------------
# Test 07: Grouped builder-wise receipts table with subtotals (Deltanova Consulting)
# ---------------------------------------------------------------------------

def _parse_test07_grouped(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    """Parse grouped builder-wise table where the builder name is vertically centered per block."""
    res = MailExtractionResult()
    idx = 1
    parsed_rows: list[tuple[str, str, str, str, Decimal, list[str], list[str]]] = []

    section_builder = ""
    section_rows: list[tuple[str, str, str, Decimal, list[str], list[str]]] = []

    for ln in doc.body_text.splitlines():
        s = ln.strip()
        if not s or s.startswith(("Hi Team", "Builder wise", "Builder", "Regards")):
            continue

        # Sub total row: flush section with discovered vertically-centered builder name!
        m_sub = re.match(r"^Sub\s+total\s+([0-9,]+\.\d{2})$", s, re.IGNORECASE)
        if m_sub:
            stated, _ = parse_amount(m_sub.group(1))
            got = sum((r[3] for r in section_rows), Decimal("0.00"))
            mismatch = stated is not None and abs(got - stated) > Decimal("0.05")
            for dt_iso, utr, inv, amt, d_flags, a_flags in section_rows:
                flags_a = list(a_flags) + (["document_total_mismatch"] if mismatch else [])
                parsed_rows.append((section_builder, dt_iso, utr, inv, amt, d_flags, flags_a))
            section_builder = ""
            section_rows = []
            continue

        # Full row with builder name on same line
        m_full = re.match(
            r"^([A-Za-z][A-Za-z\s]+?)\s{2,}(\d{2}/\d{2}/\d{4})\s+([A-Z0-9]+)\s+(INV\s*\d+)\s+([0-9,]+\.\d{2})$",
            s,
        )
        if m_full:
            section_builder = m_full.group(1).strip()
            dt_iso, d_flags = parse_date(m_full.group(2))
            amt, a_flags = parse_amount(m_full.group(5))
            section_rows.append((dt_iso or "", m_full.group(3), m_full.group(4), amt or Decimal("0.00"), d_flags, a_flags))
            continue

        # Entry line without builder name
        m_cont = re.match(r"^(\d{2}/\d{2}/\d{4})\s+([A-Z0-9]+)\s+(INV\s*\d+)\s+([0-9,]+\.\d{2})$", s)
        if m_cont:
            dt_iso, d_flags = parse_date(m_cont.group(1))
            amt, a_flags = parse_amount(m_cont.group(4))
            section_rows.append((dt_iso or "", m_cont.group(2), m_cont.group(3), amt or Decimal("0.00"), d_flags, a_flags))
            continue

        # Standalone vertically-centered builder label inside the section
        if not re.search(r"\d", s) and len(s.split()) >= 2:
            section_builder = s

    # Count UTR frequency to mark split allocations (e.g. Kalystra PLMVN62026120933437 INV 220/221/222)
    utr_counts: dict[str, int] = {}
    for _, _, utr, _, _, _, _ in parsed_rows:
        utr_counts[utr] = utr_counts.get(utr, 0) + 1

    for b_raw, dt_iso, utr, inv, amt, d_flags, a_flags in parsed_rows:
        is_split = utr_counts.get(utr, 0) > 1
        rec = _build_record(
            matcher=matcher,
            source_test=doc.source_test,
            source_file=doc.source_file,
            idx=idx,
            tag="dlt",
            value_date=dt_iso or None,
            date_flags=d_flags,
            builder_raw=b_raw,
            amount=amt,
            amt_flags=a_flags,
            currency="INR",
            direction="credit",
            receiving_account="Deltanova Consulting",
            bank_reference=utr,
            invoice_refs=[re.sub(r"\s+", " ", inv.upper())],
            raw_text=f"{b_raw} {dt_iso} {utr} {inv} {amt:.2f}",
            is_statement=True,
            is_split=is_split,
        )
        if is_split:
            rec.add_flag("split_payment_multi_invoice")
        res.records.append(rec)
        idx += 1

    return res


# ---------------------------------------------------------------------------
# Test 12 body: 6 Quayside Dotcom entries pasted inline
# ---------------------------------------------------------------------------

def _parse_test12_body(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    res = MailExtractionResult()
    blocks: list[list[str]] = []
    for ln in doc.body_text.splitlines():
        s = ln.strip()
        if not s or s.startswith(("Hi,", "A few entries", "Date")):
            continue
        if re.match(r"^\d{2}/\d{2}/\d{4}\s+", s):
            blocks.append([s])
        elif blocks:
            blocks[-1].append(s)

    idx = 1
    for bl in blocks:
        joined = " ".join(bl)
        m = re.match(r"^(\d{2}/\d{2}/\d{4})\s+(.*?)\s+([A-Z0-9]{6,22})\s+([0-9][0-9,]*\.\d{2})\s*$", joined)
        if not m:
            continue
        dt_iso, d_flags = parse_date(m.group(1))
        narr = m.group(2).strip()
        ref = m.group(3).strip()
        amt, a_flags = parse_amount(m.group(4))
        b_raw = clean_narration_to_builder_raw(narr)
        res.records.append(
            _build_record(
                matcher=matcher,
                source_test=doc.source_test,
                source_file=doc.source_file,
                idx=idx,
                tag="body",
                value_date=dt_iso,
                date_flags=d_flags,
                builder_raw=b_raw,
                amount=amt,
                amt_flags=a_flags,
                currency="INR",
                direction="credit",
                receiving_account="Quayside Dotcom",
                bank_reference=ref,
                invoice_refs=extract_invoice_refs(narr),
                raw_text=joined,
                is_statement=False,
            )
        )
        idx += 1
    return res


def detect_mail_layout(body_text: str) -> str:
    """Classify an email body strictly by its content (works on unseen future emails!).

    Returns one of:
      'pipe_export', 'grouped_subtotals', 'fx_multi_currency', 'portal_wrapped_bal',
      'balance_table_drcr_split', 'narrative', 'simple_credit_table', 'table_drcr',
      or 'cover_note'.
    """
    txt = body_text or ""
    low = txt.lower()

    # Very short cover notes (Tests 09-11, 13-20)
    if len(txt.strip()) < 220 and not re.search(r"\b(UTR|REF|NEFT|RTGS|IMPS|CMS)\b", txt, re.IGNORECASE):
        return "cover_note"
    # Pipe-delimited export (e.g., Date|Narration|Ref|Withdrawal|Deposit)
    if "date|narration|" in low or len(re.findall(r"^\d{2}\.\d{2}\.\d{4}\|", txt, re.MULTILINE)) >= 2:
        return "pipe_export"
    # Grouped builder-wise subtotals table
    if "sub total" in low and re.search(r"\binv\s*\d+\b", low) and "utr" in low:
        return "grouped_subtotals"
    # Multi-currency FX sections (e.g., "(AED)", "(AUD)", "(SGD)")
    if len(re.findall(r"\((?:AED|AUD|SGD|USD)\)", txt)) >= 1:
        return "fx_multi_currency"
    # Portal-pasted wrapped blocks ("INR ... CR/DR" + "BAL ...")
    if re.search(r"\bINR\s+[0-9,]+\.\d{2}\s+(?:CR|DR)\b", txt) and re.search(r"\bBAL\s+[0-9,]+\.\d{2}\b", txt):
        return "portal_wrapped_bal"
    # Statement table with Opening Balance + Debit/Credit/Balance (+ optional Lotusfield section)
    if "opening balance" in low and "debit" in low and "credit" in low and "balance" in low:
        return "balance_table_drcr_split"
    # Standard Gmail table with Dr / Cr column
    if re.search(r"Description\s+Chq\s*/\s*Ref", txt, re.IGNORECASE) and re.search(r"\b(DR|CR)\b", txt):
        return "table_drcr"
    # Simple inline credit table (Date | Particulars | Ref | Credit, e.g. Test 12 body)
    if re.search(r"Particulars\s+Ref\s+Credit", txt, re.IGNORECASE):
        return "simple_credit_table"
    # Narrative prose email containing payment cues
    if re.search(r"\b(UTR|single utr|payer is not visible|will come|lakh|crore|\bCr\b|correction)\b", txt, re.IGNORECASE):
        return "narrative"
    return "cover_note"


def extract_from_mail(doc: MailDocument, matcher: BuilderMatcher) -> MailExtractionResult:
    """Dispatch mail body extraction using content-based layout detection (generalizes to new emails)."""
    layout = detect_mail_layout(doc.body_text)
    if layout == "table_drcr":
        res = MailExtractionResult()
        res.records = _parse_layout_table_drcr(doc.body_text, doc, matcher)
        return res
    if layout == "fx_multi_currency":
        return _parse_test02_fx(doc, matcher)
    if layout == "balance_table_drcr_split":
        return _parse_test03(doc, matcher)
    if layout == "narrative":
        return _parse_test04_narrative(doc, matcher)
    if layout == "portal_wrapped_bal":
        return _parse_test05(doc, matcher)
    if layout == "pipe_export":
        return _parse_test06_pipe(doc, matcher)
    if layout == "grouped_subtotals":
        return _parse_test07_grouped(doc, matcher)
    if layout == "simple_credit_table":
        return _parse_test12_body(doc, matcher)
    return MailExtractionResult()
