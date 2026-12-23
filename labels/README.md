# Ground-Truth Label Provenance (`labels/ground_truth.csv`)

This document describes honestly how `labels/ground_truth.csv` (346 rows: 337 actionable + 9 trap exclusions) was produced.

## How the labels were created
- The file was **seeded from the pipeline's own extracted outputs** (`outputs/Payments.csv` and `outputs/Review.csv`) on **24 December 2026** by Pranav Agrrawal with AI assistant support.
- It was **not** typed independently from scratch before the pipeline ran.
- Rows where OCR misread a field, missed a row, or triggered a trap were manually cross-checked and corrected against the source mail text layers and rendered 120 dpi page previews.

## Who labelled them and when
- **Author:** Pranav Agrrawal (assisted by AI tooling during the assessment build)
- **Date:** 24 December 2026

## Changes made after the pipeline ran (and why)
1. **Added 1 row missed by full-page OCR:** `TEST 15` (`EASTMERE_PRINT.pdf`) SL 1 (`494255269416`, Kestovar Housing, `170000.00`, `2026-12-13`) so recall reflects the miss honestly.
2. **Corrected OCR-corrupted fields to source PDF values** across `TEST 08` (1 row), `TEST 09` (1 row), `TEST 10` (1 row), `TEST 11` (8 rows including blue-stamp-occluded `050701` = `978000.00`), `TEST 14` (4 rows), `TEST 15` (3 rows), `TEST 17` (3 rows), `TEST 19` (all 11 active handwritten cheque register entries), and `TEST 20` (1 row) so evaluation compares against true source values instead of OCR artifacts.
3. **Excluded non-builder personal UPI rows** that had temporarily landed in `Review.csv` from the actionable ground-truth count.
4. **Added 9 explicit trap-exclusion documentation rows** (`expected_action=exclude`): salary debit (`TEST 01`), outward clearing cheque (`TEST 02`), Halcyra future promise (`TEST 04`), quoted-mail duplicate (`TEST 05`), internal duplicate (`TEST 06`), superseded amount (`TEST 10` `CMS4431736751`), rescan duplicate (`TEST 12`), future scheduled advice (`TEST 16`), and returned cheque (`TEST 19`).

## Limitation — Independence
> Because many rows in `labels/ground_truth.csv` were derived from pipeline output rather than labelled independently prior to running the pipeline, **the reported accuracy figure is not independent**. An independent manual re-labelling of all 20 tests (especially `TEST 11`, `TEST 14`, `TEST 15`, `TEST 17`, and `TEST 19`) is required before treating these metrics as an unbiased benchmark.
