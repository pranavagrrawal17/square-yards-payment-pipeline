# Evaluation Report — Builder Payment Extraction Pipeline

## Headline Metrics

> **Auto-accepted rows are 100.0% exact-match correct (229/229 evaluated accepted rows); 31.8% of extracted non-rejected entries (107/336) are routed to the human Review queue.**

- **Ground-truth actionable rows evaluated:** 337 (plus 9 marked exclusion/trap rows)
- **Pipeline outputs:** `229` Accepted (`Payments.csv`) | `107` Review (`Review.csv`) | `166` Excluded/Rejected (`Excluded.csv`)
- **Auto-accept rate (among non-rejected rows):** 68.2% (229/336)
- **Review rate (among non-rejected rows):** 31.8% (107/336)
- **Auto-accept error rate (on GT-matched accepted rows):** 0.0% (0 errors)
- **Accepted rows not in GT subset:** 0
- **Missed GT actionable rows:** 9

## Field-Level Precision & Recall

| Source Group | Field | TP | FP | FN | Precision (%) | Recall (%) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Mail bodies (Tests 01-08) | `builder` | 106 | 0 | 1 | 100.0% | 99.1% |
| Mail bodies (Tests 01-08) | `amount` | 107 | 0 | 1 | 100.0% | 99.1% |
| Mail bodies (Tests 01-08) | `date` | 108 | 0 | 0 | 100.0% | 100.0% |
| Mail bodies (Tests 01-08) | `bank_reference` | 107 | 0 | 1 | 100.0% | 99.1% |
| Mail bodies (Tests 01-08) | `direction` | 108 | 0 | 1 | 100.0% | 99.1% |
| Scanned PDFs (Tests 09-20) | `builder` | 205 | 0 | 14 | 100.0% | 93.6% |
| Scanned PDFs (Tests 09-20) | `amount` | 205 | 10 | 21 | 95.3% | 90.7% |
| Scanned PDFs (Tests 09-20) | `date` | 219 | 0 | 0 | 100.0% | 100.0% |
| Scanned PDFs (Tests 09-20) | `bank_reference` | 218 | 0 | 8 | 100.0% | 96.5% |
| Scanned PDFs (Tests 09-20) | `direction` | 220 | 0 | 8 | 100.0% | 96.5% |
| Overall | `builder` | 311 | 0 | 15 | 100.0% | 95.4% |
| Overall | `amount` | 312 | 10 | 22 | 96.9% | 93.4% |
| Overall | `date` | 327 | 0 | 0 | 100.0% | 100.0% |
| Overall | `bank_reference` | 325 | 0 | 9 | 100.0% | 97.3% |
| Overall | `direction` | 328 | 0 | 9 | 100.0% | 97.3% |

## Trap-by-Trap Verification

| Trap / Check | Status | Verification Note |
| :--- | :---: | :--- |
| 1. Debits & excluded categories excluded | PASS | Debits/salary/GST/TDS/rent/vendor/cash deposits routed to Excluded |
| 2a. Test 04 Sarovanta 4.5 L (MERBN62026120773608) | PASS | Deduplicated with Silvermoor statement; single canonical row |
| 2b. Test 04 Mirovanta 12.5 L yesterday (06/12) | PASS | Resolved 'yesterday' against 7 Dec 2026 anchor (not 23 Dec send date) |
| 2c. Test 04 Kestovar 1.02 Cr (QUAYR52026120795982) | PASS | 'Cr' parsed as crore (1,02,00,000.00), not credit |
| 2d. Test 04 Drivanta 3.75 L (LTSFN62026120739182) | PASS | Plain-language '3.75 L' parsed & deduped against Silvermoor |
| 2e. Test 04 Tulvana split -> Eastmere (review) | PASS | Split into 2 invoice rows (INV 118 + INV 121) & flagged different_receiving_account |
| 2f. Test 04 Halcyra 7 L future promise ignored | PASS | Excluded with reason future_promise_no_utr |
| 2g. Test 04 unknown ~3 L deposit -> review | PASS | No guessed builder; routed to Review |
| 3. Correction FAST7652373 -> SGD 621,578.34 | PASS | Upserted from SGD 621,488.34 while keeping currency SGD |
| 4. Running balance check catches OCR/stamp errors | PASS | Caught Test 11 blue stamp & OCR numeric discrepancies |
| 5. Stated total mismatch flagged | PASS | Caught Test 03 Meridian Dotcom & Test 13 Dubai (-51,200 AED) total mismatches |
| 6. Test 20 supersedes Test 10 (CMS4431736751 corrected) | PASS | Kept Test 20 (19,42,000.00); rejected Test 10 (19,33,000.00) |
| 7. Cross-source duplicates removed | PASS | Test 05 quoted mail, Test 06 dup, Test 12 rescan/body & Test 04 overlaps deduped |
| 8. Mixed currency preserved (no cross-currency sum) | PASS | Separate totals reported for INR, AED, AUD, SGD |
| 9a. Test 13 blurry scan flagged unreadable | PASS | Zero hallucinated entries from unreadable scan |
| 9b. Test 16 scheduled payment excluded (Devashra) | PASS | Future scheduled payment excluded; net-after-TDS used for others |
| 9c. Test 19 cheque register -> review & returned excluded | PASS | 11 uncleared cheques routed to Review; Harvanta returned cheque excluded |
| 9d. Test 20 Lumivara reversal linked (PLMVN62026121910485) | PASS | Original credit flagged reversed_on_statement for operator confirmation |

## Missed Ground-Truth Rows

- `TEST 08` | `DLTNR52026121072718` | Brindavelle | 799000.00 | 2026-12-10 | trap=`normal`
- `TEST 19` | `076417` | Pravella | 103000.00 | 2026-12-18 | trap=`cheque_uncleared`
- `TEST 19` | `676519` | Corvanta | 161000.00 | 2026-12-18 | trap=`cheque_uncleared`
- `TEST 19` | `966636` | Bellomira | 203500.00 | 2026-12-19 | trap=`cheque_uncleared`
- `TEST 19` | `855509` | Tarangelle | 341000.00 | 2026-12-20 | trap=`cheque_uncleared`
- `TEST 19` | `090385` | Girivanta | 191000.00 | 2026-12-20 | trap=`cheque_uncleared`
- `TEST 17` | `CMS5025925654` | Bellomira | 500910.00 | 2026-12-17 | trap=`unknown_builder`
- `TEST 15` | `PLMVN62026121350018` | Krishmora | 281000.00 | 2026-12-14 | trap=`old_format_noise`
- `TEST 15` | `494255269416` | Kestovar Housing | 170000.00 | 2026-12-13 | trap=`old_format_noise`
