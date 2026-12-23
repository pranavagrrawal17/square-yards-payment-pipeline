Subject: Re: [Take-Home Assessment] Automated Builder Payment Extraction Pipeline

Hi Team,

Please find my solution for automating builder payment extraction from operations emails and scanned PDF statements into a Google Sheet.

**Repository:** `<INSERT_GITHUB_REPO_LINK>`

### How it works
The pipeline runs 100% offline (no bank data leaves the machine), using `pdftotext -layout` for email bodies (with Gmail header/footer stripping and embedded screenshot OCR for Test 08) and 300 dpi grayscale preprocessing + Tesseract `--psm 6` for all 14 scanned attachments (with automatic perspective dewarping, 90°/180°/270° rotation detection, deskew, blank/T&C page skipping, and per-page OCR audit logs). Output mirrors the 5 target Google Sheet tabs (`Payments`, `Review`, `Excluded`, `Log`, `Builder_Aliases`) with idempotent upserts; Google Sheets API sync is wired behind an env config flag (`ENABLE_GOOGLE_SHEETS=true`).

### Headline metrics (all 20 tests, 14 scanned PDFs / 22 pages)
- **Auto-accepted rows (`Payments.csv`):** **229** payments (**100.0%** exact-match on the evaluated ground-truth subset, **0** auto-accepted errors)
  - Separate currency totals (never summed across currencies): **INR 149,159,391.04** (214) | **AED 3,665,337.64** (6) | **AUD 115,533.15** (5) | **SGD 2,024,676.21** (4)
- **Human Review queue (`Review.csv`):** **107** rows (**31.8%** of non-rejected entries), each with flags and a cropped source PNG (`data/review_crops/`)
- **Excluded / Rejected (`Excluded.csv`):** **166** rows (debits, salary/GST/TDS/rent/bills/UPI/cash deposits, future promises, returned cheque, duplicates, and superseded entries)
- **Traps verified:** **18/18 passed** — including Test 04 narrative rules (4.5 L, 1.02 Cr, 3.75 L, yesterday = 06/12, Tulvana split to Eastmere, Halcyra promise ignored, unknown ~3 L to review), SGD correction (`FAST7652373`: `621,488.34 → 621,578.34`), Test 20 superseding Test 10 (`CMS4431736751`: `19,33,000 → 19,42,000`), Test 20 Lumivara reversal linked, Test 12 rescan deduped, Test 13 Dubai `-51,200 AED` total mismatch caught, Test 13 unreadable scan flagged without hallucination, Test 16 future scheduled advice excluded (net-after-TDS used), and Test 19 uncleared cheques routed to review with Harvanta returned cheque excluded.

### Field-level Precision / Recall
- **Mail bodies (Tests 01–08):** builder 100.0% / 99.1%, amount 100.0% / 99.1%, date 100.0% / 100.0%, bank reference 100.0% / 99.1%, direction 100.0% / 99.1%
- **Scanned PDFs (Tests 09–20):** builder 100.0% / 93.6%, amount 95.3% / 90.7%, date 100.0% / 100.0%, bank reference 100.0% / 96.5%, direction 100.0% / 96.5%

*(Full report in `reports/evaluation.md`; limitations and production hardening steps in `LIMITATIONS.md`.)*

### A few clarifying questions before moving to production
1. **Builder master list:** Is there an authoritative CRM/ERP master list (including SPV/project-company aliases) we can sync against? Two names in the samples (`Pellorin Buildcon Pvt Ltd` and `Dunmarrow Ventures LLP`) are not in the Test 01 table and were held in Review.
2. **Bank reference formats:** Can you confirm the expected UTR/reference format for each bank (including international banks) so we can tighten validation and catch single-character OCR swaps earlier?
3. **Currencies & reversals:** Should international receipts (`AED`, `AUD`, `SGD`) be tracked in separate tabs or converted via an official FX rate table? Also, when a credit is later reversed on the same statement (e.g., Lumivara `PLMVN62026121910485` in Test 20), should both legs be auto-excluded or kept in Review for ops confirmation?

Happy to walk through the code and review queue on a call.

Best regards,
Pranav
