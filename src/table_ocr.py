"""Targeted offline cell-level OpenCV table OCR rescuer (numeric whitelist + balance gate).

Runs ONLY on scanned statement rows that failed running-balance reconciliation or had
missing/malformed amounts after full-page Tesseract `--psm 6`. Never guesses:
a rescued cell value is accepted ONLY if it parses as a valid 2-decimal amount AND
satisfies the exact running-balance invariant (`prev ± amount == curr`, tol=0.05).
"""
from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pytesseract

from src.config import TESSERACT_BIN
from src.models import AuditEvent, PaymentRecord, utc_now_iso
from src.normalize import parse_amount

pytesseract.pytesseract.tesseract_cmd = TESSERACT_BIN


def _clean_cell_borders(cell: np.ndarray) -> np.ndarray:
    """Remove thin outer table border lines and add white padding for `--psm 7`."""
    h, w = cell.shape[:2]
    if h < 10 or w < 15:
        return cell
    out = cell.copy()
    # Strip any nearly-solid dark border rows/cols near the edges
    pad_r = min(4, h // 6)
    pad_c = min(4, w // 10)
    out = out[pad_r : h - pad_r, pad_c : w - pad_c]
    # Upscale small cells so Tesseract digit shapes are crisp
    if out.shape[0] < 48:
        scale = 2.0
        out = cv2.resize(out, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    # Remove faint gray watermark/paper background (keep dark ink sharp)
    bg = cv2.GaussianBlur(out, (31, 31), 0)
    norm = cv2.divide(out, np.maximum(bg, 1), scale=255)
    # Mild contrast boost + white border margin
    norm = cv2.convertScaleAbs(norm, alpha=1.2, beta=-20)
    norm = cv2.copyMakeBorder(norm, 12, 12, 16, 16, cv2.BORDER_CONSTANT, value=255)
    return norm


def _ocr_numeric_cell(gray_img: np.ndarray, bbox_norm: tuple[float, float, float, float], x0_n: float, x1_n: float, is_cd: bool = False) -> Optional[Decimal]:
    """Crop a single cell `(y0..y1, x0_n..x1_n)` and OCR strictly with numeric whitelist."""
    h, w = gray_img.shape[:2]
    _, y0_n, _, y1_n = bbox_norm
    # Only take the first text row height (amounts sit on line 1 of wrapped rows)
    row_h = max(0.015, min(y1_n - y0_n, 0.032))
    py0 = max(0, int((y0_n - 0.004) * h))
    py1 = min(h, int((y0_n + row_h + 0.004) * h))
    px0 = max(0, int(x0_n * w))
    px1 = min(w, int(x1_n * w))
    if py1 - py0 < 12 or px1 - px0 < 20:
        return None

    cell = _clean_cell_borders(gray_img[py0:py1, px0:px1])
    if float(np.mean(cell < 180)) < 0.004:
        return None

    # First try grayscale normalized, then Otsu binary
    for variant in (
        cell,
        cv2.threshold(cell, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1],
    ):
        cfg = "--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789.,"
        raw = pytesseract.image_to_string(variant, config=cfg).strip()
        raw = re.sub(r"\s+", "", raw)
        # Allow comma-decimal OCR read like "109740,90" ONLY when strictly 2 trailing digits
        if re.fullmatch(r"\d{4,},\d{2}", raw):
            raw = raw[:-3] + "." + raw[-2:]
        m = re.search(r"([0-9][0-9,]*\.\d{2})", raw)
        if m:
            val, _ = parse_amount(m.group(1))
            if val is not None and val > Decimal("0.00"):
                return val
    return None


def _detect_numeric_x_bands(gray_img: np.ndarray, sample_lines: list[dict]) -> list[tuple[float, float]]:
    """Return candidate normalized x-spans for `(debit, credit, balance)` numeric columns."""
    # Default safe bands matching standard Indian bank statement layouts
    # (automatically refined via vertical lines if present)
    h, w = gray_img.shape[:2]
    thr = cv2.threshold(gray_img, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    vert_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(40, h // 12)))
    vlines = cv2.morphologyEx(thr, cv2.MORPH_OPEN, vert_k, iterations=1)
    proj = np.sum(vlines > 0, axis=0)
    # Find vertical line peaks in right 45% of page
    xs: list[int] = []
    in_peak = False
    start = 0
    threshold = h * 0.20
    for x in range(int(w * 0.50), w):
        if proj[x] > threshold and not in_peak:
            in_peak = True
            start = x
        elif proj[x] <= threshold and in_peak:
            in_peak = False
            xs.append((start + x) // 2)
    if in_peak:
        xs.append((start + w) // 2)

    bands: list[tuple[float, float]] = []
    if len(xs) >= 3:
        for i in range(len(xs) - 1):
            a, b = xs[i] / float(w), xs[i + 1] / float(w)
            if 0.04 <= (b - a) <= 0.20:
                bands.append((a, b))
    if not bands:
        # Fallback for borderless old-format printouts (e.g. EASTMERE_PRINT.pdf)
        bands = [(0.66, 0.77), (0.77, 0.88), (0.88, 0.98)]
    return bands


def rescue_balance_mismatches_with_cell_ocr(
    records: list[PaymentRecord],
    opening_balances: dict[tuple[str, str], tuple[Decimal, bool]],
    page_images: dict[tuple[str, int], Path],
    tolerance: Decimal = Decimal("0.05"),
) -> list[AuditEvent]:
    """Targeted OpenCV cell-OCR rescue strictly gated by running-balance verification.

    Re-OCRs ONLY the numeric cell(s) of rows flagged with `balance_mismatch` or
    `missing_amount` / `invalid_amount_format` and updates the record ONLY if the
    new OCR'd number makes `prev_balance ± amount == curr_balance` match exactly!
    """
    events: list[AuditEvent] = []
    gray_cache: dict[Path, np.ndarray] = {}
    bands_cache: dict[Path, list[tuple[float, float]]] = {}

    groups: dict[tuple[str, str], list[PaymentRecord]] = defaultdict(list)
    for r in records:
        if r.is_statement_source and r.running_balance is not None:
            groups[(r.source_file, r.receiving_account)].append(r)

    for key, rows in groups.items():
        if key not in opening_balances:
            prev_bal: Optional[Decimal] = rows[0].running_balance
            prev_dr = rows[0].balance_is_dr
            start_idx = 1
        else:
            prev_bal, prev_dr = opening_balances[key]
            start_idx = 0

        for i in range(start_idx, len(rows)):
            r = rows[i]
            curr_bal = r.running_balance
            needs_rescue = any(
                f in r.flags
                for f in ("balance_mismatch", "missing_amount", "invalid_amount_format")
            )
            if not needs_rescue or r.bbox is None or prev_bal is None or curr_bal is None:
                prev_bal = curr_bal
                prev_dr = r.balance_is_dr
                continue

            img_path = page_images.get((r.source_file, r.page))
            if not img_path or not img_path.exists():
                prev_bal = curr_bal
                prev_dr = r.balance_is_dr
                continue

            if img_path not in gray_cache:
                g = cv2.imread(str(img_path), cv2.IMREAD_GRAYSCALE)
                if g is None:
                    prev_bal = curr_bal
                    prev_dr = r.balance_is_dr
                    continue
                gray_cache[img_path] = g
                bands_cache[img_path] = _detect_numeric_x_bands(g, [])

            gray = gray_cache[img_path]
            bands = bands_cache[img_path]
            is_dr = r.balance_is_dr or prev_dr

            # Try cell-OCR on each numeric column band (excluding the rightmost balance column)
            # AND also try re-reading balance itself if needed.
            candidate_amts: list[Decimal] = []
            for x0_n, x1_n in bands[:-1] if len(bands) >= 2 else bands:
                val = _ocr_numeric_cell(gray, r.bbox, x0_n, x1_n)
                if val is not None:
                    candidate_amts.append(val)

            rescued_amt: Optional[Decimal] = None
            rescued_dir: Optional[str] = None
            for cand in candidate_amts:
                exp_cr = (prev_bal - cand) if is_dr else (prev_bal + cand)
                exp_dr = (prev_bal + cand) if is_dr else (prev_bal - cand)
                if abs(exp_cr - curr_bal) <= tolerance:
                    rescued_amt, rescued_dir = cand, "credit"
                    break
                if abs(exp_dr - curr_bal) <= tolerance:
                    rescued_amt, rescued_dir = cand, "debit"
                    break

            # Also check if the CURRENT amount reconciles against a rescued closing balance cell
            # Safety invariant: require next-row agreement too (when a next row exists) so a
            # corrupted prev_bal never tricks us into accepting a truncated curr_bal!
            rescued_bal: Optional[Decimal] = None
            if rescued_amt is None and r.amount is not None and bands:
                bx0, bx1 = bands[-1]
                bal_cand = _ocr_numeric_cell(gray, r.bbox, bx0, bx1)
                if bal_cand is not None:
                    exp_cr = (prev_bal - r.amount) if is_dr else (prev_bal + r.amount)
                    exp_dr = (prev_bal + r.amount) if is_dr else (prev_bal - r.amount)
                    prev_ok = (
                        (r.direction == "credit" and abs(exp_cr - bal_cand) <= tolerance)
                        or (r.direction == "debit" and abs(exp_dr - bal_cand) <= tolerance)
                    )
                    next_ok = True
                    if prev_ok and (i + 1) < len(rows):
                        nxt = rows[i + 1]
                        if nxt.amount is not None and nxt.running_balance is not None:
                            n_dr = nxt.balance_is_dr or r.balance_is_dr
                            n_exp_cr = (bal_cand - nxt.amount) if n_dr else (bal_cand + nxt.amount)
                            n_exp_dr = (bal_cand + nxt.amount) if n_dr else (bal_cand - nxt.amount)
                            next_ok = (
                                (nxt.direction == "credit" and abs(n_exp_cr - nxt.running_balance) <= tolerance)
                                or (nxt.direction == "debit" and abs(n_exp_dr - nxt.running_balance) <= tolerance)
                            )
                    if prev_ok and next_ok:
                        rescued_bal = bal_cand

            if rescued_amt is not None and rescued_dir is not None:
                old_amt = r.amount
                old_dir = r.direction
                r.amount = rescued_amt
                r.direction = rescued_dir
                r.flags = [
                    f for f in r.flags
                    if f not in {"balance_mismatch", "missing_amount", "invalid_amount_format", "amount_missing_check_balance_hint"}
                ]
                r.add_flag("ocr_cell_rescued_by_balance")
                r.extraction_method += "+cell_psm7_whitelist"
                r.notes = (
                    (r.notes + " | " if r.notes else "")
                    + f"Cell OCR rescued amt {old_amt}->{rescued_amt:.2f} ({old_dir}->{rescued_dir}), balance verified"
                )
                events.append(
                    AuditEvent(
                        utc_now_iso(),
                        "CELL_OCR_RESCUED",
                        r.source_test,
                        r.source_file,
                        f"{r.record_id}: amt {old_amt} -> {rescued_amt:.2f} ({rescued_dir}) verified by running balance",
                    )
                )
            elif rescued_bal is not None:
                old_bal = r.running_balance
                r.running_balance = rescued_bal
                curr_bal = rescued_bal
                r.flags = [f for f in r.flags if f != "balance_mismatch"]
                r.add_flag("ocr_balance_cell_rescued")
                r.extraction_method += "+cell_psm7_whitelist"
                r.notes = (
                    (r.notes + " | " if r.notes else "")
                    + f"Cell OCR rescued closing balance {old_bal}->{rescued_bal:.2f}, verified"
                )
                events.append(
                    AuditEvent(
                        utc_now_iso(),
                        "CELL_OCR_BALANCE_RESCUED",
                        r.source_test,
                        r.source_file,
                        f"{r.record_id}: balance {old_bal} -> {rescued_bal:.2f} verified by running balance",
                    )
                )

            prev_bal = curr_bal
            prev_dr = r.balance_is_dr

    return events
