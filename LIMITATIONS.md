# Limitations & Next Steps

This pipeline optimizes for **zero silent errors** in the automated `Payments` sheet: when OCR quality, column alignment, balance checks, or builder matching fall below threshold, the row is routed to `Review` with a source crop rather than guessed.

---

## Known Limitations (Current Run)

1. **Handwritten Cheque Register (`Test 19`, `Cheque_register.pdf`)**
   - Tesseract `--psm 6` reads most builder names correctly (`Pravella`, `Ruvelle`, `Corvanta`, `Jadevale`, `Bellomira`, `Solvanta`, `Meghvanta`, `Tarangelle`, `Girivanta`, `Zenkora`, `Krishmora`) and detects the crossed-out `Harvanta` returned cheque, but misreads several handwritten digits (`076417` → `0764917`, `966636` → `766636`, `3,09,500` → `3,07,500`).
   - All 11 active cheques are safely routed to `Review` (uncleared cheques should not enter `Payments` until bank realization anyway).

2. **Severely Blurred / Unreadable Scan (`Test 13`, `Eastmere_Capital_14-12-2026.pdf`)**
   - OCR mean confidence is `21.4%`. The pipeline refuses to hallucinate rows and emits a single `Review` item requesting a rescan.

3. **Stamp Occlusion on Smartphone Photo (`Test 11`, `IMG_20261213_104512.pdf`)**
   - Perspective dewarping cleans up the angled photo nicely, but the blue `"CHECKED"` stamp physically covers the credit amount on cheque `050701` (Kestovar Housing Finance Ltd), and glare/shadow lowers OCR confidence on lower rows (`10/17` balance mismatches).
   - Running-balance verification catches the missing amount and records the balance-implied hint (`9,78,000.00`) in `notes` while keeping the row in `Review` for human sign-off.

4. **Diagonal Watermark & Legacy Dot-Matrix Noise (`Test 17` & `Test 15`)**
   - `Deltanova_Capital_17Dec.pdf` (180° rotated + diagonal `"FILE COPY"` watermark) is automatically rotated upright, but watermark strokes corrupt a few narration/digit reads (`Bluequarry` → `NSFPATSEN STEPTOE QUARRY`, `2,75,530` → `2,78,580`). All 3 bad rows fail balance checks and the total check flags the whole sheet to `Review`.
   - `EASTMERE_PRINT.pdf` (noisy legacy background, no commas, `DDMMMYY` dates) produces occasional OCR glitches (`456070` → `456970`, `109740.90` → `109740,90`, `15DEC26` → `A5DEC26`). All affected rows are caught by format/date/balance validators and sent to `Review`.

5. **Combined Two-Account PDF (`Test 14`, `Lotusfield_combined.pdf`)**
   - Both accounts (`Sample Yards Capital` and `Sample Yards Interiors`) are separated cleanly and their debit totals match exactly, but minor OCR column shifts/digit reads (`17,76,000` → `76,000`, `10,67,792.08` → `40,67,792.08`) trigger balance/total mismatches, routing all credits to `Review` until corrected.

6. **Unknown Builders Not in Master Alias Table**
   - `DUNMARROW VENTURES LLP` (Tests 03, 10, 14) and `PELLORIN BUILDCON PVT LTD` (Tests 09, 12, 15) are not in the 45-builder master list shared in Test 01. Our brand-core guard intentionally prevents false fuzzy matching (e.g., against `Wyndelle Buildcon`) and routes them to `Review`.

7. **Upstream Statement Discrepancies**
   - `Test 03` (`Meridian Dotcom`): stated `Total` (`16,21,320.00`) disagrees with the actual entries; flagged `document_total_mismatch`.
   - `Test 13` (`Crescent_Gulf_Dubai_Dec.pdf`, AED): the 10 printed credit rows sum to `4,486,478.48 AED` and reconcile exactly with the running balance (`5,729,671.52 Dr`), whereas the statement footer claims `Credit count: 11`, `Credit total: 4,537,678.48 AED` (`-51,200.00 AED` difference). All 10 rows are flagged `document_total_mismatch` and sent to `Review`.

8. **Test 04 / Test 10 Cross-Source Exact Match Dependency**
   - Two narrative items (`Test 04` Tulvana split to `Eastmere Capital` and unknown `~3 L` deposit in `Silvermoor`) intentionally stay in `Review` because Eastmere's 14 Dec scan is unreadable and the unknown deposit has no payer/UTR.

---

## Next Steps for Production Hardening

1. **Email ingestion & attachment downloading:** Connect to Gmail API / IMAP (read-only OAuth scope) to automatically pull `[TEST ...]` / daily operations emails and attachments instead of manual PDF printouts.
2. **Table-aware OCR / cell extraction:** For scanned statements (`Test 11, 14, 15, 17`), detect horizontal/vertical table gridlines with OpenCV and OCR **individual cells** with `--psm 7` (single line) + numeric whitelist `0123456789.,` for Amount/Balance columns. That alone eliminates almost all `1 ↔ 7`, `0 ↔ 9`, and space-before-comma glitches.
3. **Color-channel stamp suppression:** On stamped photos (`Test 11`), apply HSV/blue-channel suppression before OCRing the Amount cell while keeping the original color crop for audit.
4. **Local Vision-Language Model (VLM) fallback for handwriting & hard scans:** Route only low-confidence pages (`Cheque_register.pdf`, `IMG_20261213_104512.pdf`, `Deltanova_Capital_17Dec.pdf`) to an **on-prem/offline** VLM (e.g., Qwen2.5-VL via Ollama, zero external API calls) and cross-check its output against the running-balance invariant.
5. **Human-in-the-loop feedback loop:** Add a simple approval column in the `Review` Google Sheet tab so once ops approves a new builder alias (e.g., `Pellorin Buildcon`, `Dunmarrow Ventures`), it is appended to `Builder_Aliases` for future runs.
6. **Direct reconciliation of Payment Advices & Statements:** Match `Test 16` payment advices (net-after-TDS) against bank statement UTRs once the statement arrives, keeping gross/TDS/net linked on one invoice ledger.
7. **Alerting & SLA monitoring:** Send a daily Slack/email digest summarizing `Accepted` totals by currency, count of `Review` rows, unreadable scans needing rescan requests, and any `document_total_mismatch` anomalies.
