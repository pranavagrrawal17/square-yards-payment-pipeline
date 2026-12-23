# Limitations & Next Steps

This pipeline routes uncertain rows to `Review` with a source crop rather than guessing: when OCR quality, column alignment, balance checks, or builder matching fall below threshold, rows are held for human review. On the labelled ground truth (`labels/ground_truth.csv`), 0 of 229 accepted rows were wrong, 9 expected rows were not captured, and the scanned `amount` field had 10 false positives (all held in `Review.csv`). See [`labels/README.md`](labels/README.md) regarding label independence.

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

## Missed Expected Rows (9)

The following 9 ground-truth rows were not matched by their reference/amount in the pipeline outputs:

1. `TEST 08` (`test 8.pdf`) — ref `DLTNR52026121072718` (Brindavelle, `799000.00`, `2026-12-10`): OCR read `DLTNRS` instead of `DLTNR5` in the Ref column, so the row landed in `Review.csv` (`test08_s1_002`) with `missing_bank_reference`.
2. `TEST 19` (`Cheque_register.pdf`) — ref `076417` (Pravella, `103000.00`, `2026-12-18`): handwritten cheque digits misread by Tesseract.
3. `TEST 19` (`Cheque_register.pdf`) — ref `676519` (Corvanta, `161000.00`, `2026-12-18`): handwritten cheque digits misread by Tesseract.
4. `TEST 19` (`Cheque_register.pdf`) — ref `966636` (Bellomira, `203500.00`, `2026-12-19`): handwritten cheque digits misread by Tesseract.
5. `TEST 19` (`Cheque_register.pdf`) — ref `855509` (Tarangelle, `341000.00`, `2026-12-20`): handwritten cheque digits misread by Tesseract.
6. `TEST 19` (`Cheque_register.pdf`) — ref `090385` (Girivanta, `191000.00`, `2026-12-20`): handwritten cheque digits misread by Tesseract.
7. `TEST 17` (`Deltanova_Capital_17Dec.pdf`) — ref `CMS5025925654` (Bellomira, `500910.00`, `2026-12-17`): `"FILE COPY"` watermark corrupted `CMS/` into `CMSICMS5025925654`, so the row landed in `Review.csv` with `missing_bank_reference`.
8. `TEST 15` (`EASTMERE_PRINT.pdf`) — ref `PLMVN62026121350018` (Krishmora, `281000.00`, `2026-12-14`): legacy noise corrupted the UTR/narration alignment.
9. `TEST 15` (`EASTMERE_PRINT.pdf`) — ref `494255269416` (Kestovar Housing, `170000.00`, `2026-12-13`): row SL 1 dropped by full-page Tesseract on the noisy legacy printout.

## Scanned `amount` False Positives (10, all in `Review.csv`)

1. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_002`, ref `315462`): extracted `5462280500.00` vs ground truth `280500.00` (cheque digits glued into amount by OCR).
2. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_004`, ref `030588`): extracted `88116000.00` vs ground truth `116000.00`.
3. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_006`, ref `570487`): extracted `487307500.00` vs ground truth `309500.00`.
4. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_008`, ref `272745`): extracted `2745222000.00` vs ground truth `222000.00`.
5. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_011`, ref `495423`): extracted `423278500.00` vs ground truth `278500.00`.
6. `TEST 19` (`Cheque_register.pdf`, `test19_cheque_s1_012`, ref `268320`): extracted `26832086000.00` vs ground truth `86000.00`.
7. `TEST 15` (`EASTMERE_PRINT.pdf`, `test15_eastme_s1_001`, ref `CMS6488285729`): extracted `456970.00` vs ground truth `456070.00` (caught by `balance_mismatch`).
8. `TEST 15` (`EASTMERE_PRINT.pdf`, `test15_eastme_s1_025`, ref `CMS1776039972`): extracted `10974090.00` vs ground truth `109740.00` (comma misread for dot; caught by `balance_mismatch`).
9. `TEST 11` (`IMG_20261213_104512.pdf`, `test11_img202_s1_010`, ref `NGTBN62026121326524`): extracted `6120.00` vs ground truth `276120.00` (dropped leading `27`; caught by `balance_mismatch`).
10. `TEST 14` (`Lotusfield_combined.pdf`, `test14_lotusf_s2_032`, ref `PLMVN62026121520229`): extracted `4067792.08` vs ground truth `1067792.08` (`1` misread as `4`; caught by `balance_mismatch`).

---

## Next Steps for Production Hardening

1. **Email ingestion & attachment downloading:** Connect to Gmail API / IMAP (read-only OAuth scope) to automatically pull `[TEST ...]` / daily operations emails and attachments instead of manual PDF printouts.
2. **Table-aware OCR / cell extraction:** For scanned statements (`Test 11, 14, 15, 17`), detect horizontal/vertical table gridlines with OpenCV and OCR **individual cells** with `--psm 7` (single line) + numeric whitelist `0123456789.,` for Amount/Balance columns. That alone eliminates almost all `1 ↔ 7`, `0 ↔ 9`, and space-before-comma glitches.
3. **Color-channel stamp suppression:** On stamped photos (`Test 11`), apply HSV/blue-channel suppression before OCRing the Amount cell while keeping the original color crop for audit.
4. **Local Vision-Language Model (VLM) fallback for handwriting & hard scans:** Route only low-confidence pages (`Cheque_register.pdf`, `IMG_20261213_104512.pdf`, `Deltanova_Capital_17Dec.pdf`) to an **on-prem/offline** VLM (e.g., Qwen2.5-VL via Ollama, zero external API calls) and cross-check its output against the running-balance invariant.
5. **Human-in-the-loop feedback loop:** Add a simple approval column in the `Review` Google Sheet tab so once ops approves a new builder alias (e.g., `Pellorin Buildcon`, `Dunmarrow Ventures`), it is appended to `Builder_Aliases` for future runs.
6. **Direct reconciliation of Payment Advices & Statements:** Match `Test 16` payment advices (net-after-TDS) against bank statement UTRs once the statement arrives, keeping gross/TDS/net linked on one invoice ledger.
7. **Alerting & SLA monitoring:** Send a daily Slack/email digest summarizing `Accepted` totals by currency, count of `Review` rows, unreadable scans needing rescan requests, and any `document_total_mismatch` anomalies.
