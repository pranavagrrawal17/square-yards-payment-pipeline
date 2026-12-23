# Builder Payment Receipt Extraction Pipeline

## Start here

Read these three files first:
1. [`outputs/Payments.csv`](outputs/Payments.csv) — accepted builder payment receipts (229 rows).
2. [`reports/evaluation.md`](reports/evaluation.md) — per-field precision/recall, misses, false positives, and trap checks.
3. [`LIMITATIONS.md`](LIMITATIONS.md) — what failed, what needs human review, and known limitations.

### Input layout

> Raw PDFs are not included in this repository for privacy, so reviewers must supply them locally to reproduce the results.

```text
inputs/
├── mails/                                # 20 Gmail-printed PDFs (Test 1 to Test 20)
│   └── *.pdf                             # Any filename works if [TEST XX] is in the subject (or digits in the filename)
└── attachments/                          # 14 scanned PDFs for Tests 9 to 20 (exact names from src/config.py)
    ├── Meridian_Capital_11-12-2026.pdf   # TEST 09
    ├── Silvermoor_Capital_06-12Dec.pdf   # TEST 10
    ├── IMG_20261213_104512.pdf           # TEST 11
    ├── Meridian_stmt_rescan.pdf          # TEST 12
    ├── scan0042.pdf                      # TEST 12
    ├── Eastmere_Capital_14-12-2026.pdf   # TEST 13
    ├── Crescent_Gulf_Dubai_Dec.pdf       # TEST 13
    ├── Lotusfield_combined.pdf           # TEST 14
    ├── EASTMERE_PRINT.pdf                # TEST 15
    ├── Payment_advices_16_Dec.pdf        # TEST 16
    ├── Deltanova_Capital_17Dec.pdf       # TEST 17
    ├── Harbourline_full_set.pdf          # TEST 18
    ├── Cheque_register.pdf               # TEST 19
    └── Silvermoor_Capital_revised.pdf    # TEST 20
```

Unlisted attachment filenames are also accepted via content-based auto-detection in `src/extract_scan.py`, though using the names above reproduces the exact `source_test` labels and `record_id` prefixes in `outputs/`.

### How to run

```bash
# Run the full pipeline (rebuilds outputs/ atomically only if the run succeeds)
.venv/bin/python -m src.pipeline --fresh

# Verify reproducibility into a temporary folder without modifying outputs/
.venv/bin/python scripts/check_reproduce.py
```

The full run takes **more than 5 minutes on a normal laptop** (300 dpi grayscale rendering + Tesseract OCR across 22 scanned pages + targeted cell-OCR rescue) and prints live progress for each mail and attachment PDF. If either input folder is missing or empty, it exits non-zero without touching `outputs/`.

### Summary of results

- **Accepted rows (`outputs/Payments.csv`):** 229. On the labelled ground truth, 0 accepted rows were wrong.
- **Overall:** 9 expected rows were not captured by the pipeline, and the scanned `amount` field has 10 false positives (all 10 in `outputs/Review.csv`). See [`reports/evaluation.md`](reports/evaluation.md) and [`LIMITATIONS.md`](LIMITATIONS.md) for the full list.
- **Review rows (`outputs/Review.csv`):** 107. **Excluded rows (`outputs/Excluded.csv`):** 166.
- *Note on ground-truth independence:* see [`labels/README.md`](labels/README.md).

---

An offline, auditable, production-style pipeline that extracts builder payment receipts from Gmail-printed operations emails (`Test 01–08`, `Test 12` body) and scanned PDF attachments (`Test 09–20`, 14 PDFs / 22 pages), normalizes Indian & multi-currency formats, verifies running balances and stated totals, catches duplicates/corrections/supersessions, and routes uncertain rows to a human **Review** queue with cropped source-image evidence — writing idempotently to a 5-tab CSV mirror and (optionally) Google Sheets.

> **Core design principle:** Never guess or fabricate a value. Prefer a flagged `review` row with a cropped image of the source document over a wrong automatic entry in `Payments`.

---

## Architecture

```text
  inputs/mails/*.pdf (20)                    inputs/attachments/*.pdf (14, 22 pages)
  (user-supplied Gmail PDFs)                 (user-supplied scanned PDFs)
           │                                                  │
           ▼                                                  ▼
   pdftotext -layout                               PyMuPDF 300 dpi grayscale
   + Gmail chrome strip                            + blank/T&C detection
   + embedded img extract (Test 08)                + photo perspective dewarp (Test 11)
           │                                       + OSD/fallback 90/180/270 rot (Test 12,17,18)
           │                                       + skew correction & bg/watermark norm
           │                                       + Tesseract --psm 6 (OFFLINE, audit .txt saved)
           ▼                                                  │
   src/extract_mail.py                                        ▼
   (tables, FX, pipe, grouped,                        src/extract_scan.py
    narrative Test 04, Test 12 body)                  (geometric column parser, C/D,
           │                                           Dr-balance AED, advices, cheque reg.)
           └──────────────────────┬───────────────────────────┘
                                  ▼
                   src/normalize.py
                   • Indian (12,16,000.00) & plain-language ("4.5 lakh", "1.02 Cr", "3.75 L")
                   • Dates (DD/MM/YY(YY), DD-MMM-YYYY, DD.MM.YYYY) & anchor-relative ("today"/"yesterday")
                   • Narration parsing + BuilderMatcher (45 builders + SPV aliases + brand-core guard)
                                  │
                                  ▼
                   src/validate.py & src/dedupe.py
                   • Trap 1: Exclude debits & non-builder categories (salary, GST, TDS, rent, UPI, cash...)
                   • Trap 2: Narrative rules (split invoices, different account, promises, unknown payer)
                   • Trap 3: Upsert corrections by bank_reference (FAST7652373 -> SGD 621,578.34)
                   • Trap 4: Running balance check (normal Cr & overdraft Dr accounts)
                   • Trap 5: Stated document total & subtotal checks
                   • Trap 6: Supersession (Test 20 overrides Test 10 incl. CMS4431736751; rescan dedupe)
                   • Trap 7: Cross-source & internal duplicate removal (preserving split allocations)
                   • Reversal linking (Test 20 Lumivara PLMVN62026121910485)
                                  │
                                  ▼
         ┌────────────────────────┼────────────────────────┐
         ▼                        ▼                        ▼
  outputs/Payments.csv     outputs/Review.csv      outputs/Excluded.csv
  (accepted ONLY)          (flags + crop PNGs)     (rejected + reasons)
         │                        │                        │
         └──────────────┬─────────┴────────────────────────┘
                        ▼
        outputs/Log.csv & outputs/Builder_Aliases.csv
        (+ optional Google Sheets API sync behind env flag)
```

---

## Quick Start (One Command)

### Prerequisites
- Python 3.11+ with a virtual environment created from `requirements.txt`
- Local offline binaries on `PATH`: **Tesseract OCR** (`eng`, `osd`) and **Poppler** (`pdftotext`, `pdftoppm`, `pdfimages`)
  - Optional env var overrides: `TESSERACT_BIN`, `PDFTOTEXT_BIN`, `PDFIMAGES_BIN`, `PDFTOPPM_BIN`

**Install system tools:**
- **macOS (Homebrew):**
  ```bash
  brew install tesseract poppler
  ```
- **Linux (Debian / Ubuntu):**
  ```bash
  sudo apt-get update && sudo apt-get install -y tesseract-ocr poppler-utils
  ```
- **Windows:**
  Install Tesseract (e.g., UB Mannheim build) and Poppler for Windows, and add both `bin` folders to your system `PATH` (or set `TESSERACT_BIN` / `PDFTOTEXT_BIN` / `PDFIMAGES_BIN` / `PDFTOPPM_BIN`).

```bash
# Install Python dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Verify reproducibility (runs into a temp folder and compares against outputs/)
.venv/bin/python scripts/check_reproduce.py

# Run the full end-to-end extraction pipeline (writes outputs/ atomically on success)
.venv/bin/python -m src.pipeline --fresh

# Run idempotent upsert mode (re-running will NOT duplicate rows)
.venv/bin/python -m src.pipeline

# Run unit tests
.venv/bin/pytest -v

# Run evaluation against hand-labeled ground truth
.venv/bin/python -m src.evaluate

# Rebuild and open the offline monitoring dashboard
.venv/bin/python -m src.build_dashboard
open dashboard/index.html
```

> **Note:** Running `src/pipeline.py` automatically rebuilds `dashboard/index.html` after every run. You can also serve the project root locally (`python3 -m http.server 8000` → `http://localhost:8000/dashboard/`) to browse Review crop previews cleanly across all browsers.

---

## Output Tabs (`outputs/` -> mirrors Google Sheet)

| Tab / CSV | Contents |
| :--- | :--- |
| `Payments.csv` | **Accepted rows only.** All required fields present, amount > 0, valid date, confidently matched builder, balance check passed, not a duplicate. Separate currency totals (`INR`, `AED`, `AUD`, `SGD` are never summed together). |
| `Review.csv` | Flagged rows with exact `flags`, `notes`, `provenance`, and `crop_path` pointing to a padded PNG crop under `data/review_crops/`. |
| `Excluded.csv` | Debits, non-builder categories (salary, GST, TDS, rent, vendor, electricity, courier, insurance, bank charges, cash deposit, interest, own transfer, NEFT return, personal UPI), future promises/scheduled advices, returned cheque, duplicates, and superseded rows — each with a clear `reason`. |
| `Log.csv` | Timestamped audit events: file counts, page skips (blank / T&C), balance checks, total checks, corrections applied, supersessions, duplicate removals, reversal links, and run summaries. |
| `Builder_Aliases.csv` | Master list of 45 builders and their SPV / project-company aliases extracted from Test 01 (e.g., `Bluequarry Infratech LLP → Halcyra`). |

---

## Direct Gmail Connection (Optional, Read-Only)

`src/mail_connector.py` connects directly to Gmail/Workspace in **strictly read-only** mode (`readonly=True` for IMAP, `gmail.readonly` for Gmail API), saves new PDF attachments to `inputs/attachments/` and email bodies/inline images to `inputs/mails_fetched/`, and tracks processed `Message-ID`s in `data/processed_messages.json` so re-runs never re-import the same email.

**Option A — IMAP + Gmail App Password (simplest, no GCP setup):**
1. Enable 2-Step Verification in your Google Account and create a **Gmail App Password**.
2. Export env vars and run:

```bash
export ENABLE_MAIL_CONNECTOR=true
export MAIL_PROVIDER=imap
export IMAP_USER="you@gmail.com"
export IMAP_APP_PASSWORD="<16-char-app-password>"
export MAIL_SEARCH_QUERY='SUBJECT "[TEST"'
.venv/bin/python -m src.pipeline --fetch-mail
```

**Option B — Official Gmail API (OAuth2, `gmail.readonly`):**
```bash
export ENABLE_MAIL_CONNECTOR=true
export MAIL_PROVIDER=gmail_api
export GMAIL_OAUTH_CREDENTIALS_JSON="/secure/path/oauth_client.json"
export MAIL_SEARCH_QUERY='subject:[TEST'
.venv/bin/python -m src.pipeline --fetch-mail
```
*(Requires `pip install google-api-python-client google-auth-oauthlib`. Never commit credentials or tokens to git.)*

---

## Google Sheets API Setup (Optional, behind config flag)

By default, the pipeline runs **100% offline** and writes the 5 local CSV tabs. To mirror them into a live Google Sheet:

1. Create a Google Cloud project and enable the **Google Sheets API**.
2. Create a Service Account, download its JSON key locally (never commit it to git).
3. Create a target Google Sheet and share it with the service account email (`Editor`).
4. Set environment variables and run:

```bash
export ENABLE_GOOGLE_SHEETS=true
export GOOGLE_SHEET_ID="<your_spreadsheet_id>"
export GOOGLE_SERVICE_ACCOUNT_JSON="/secure/path/service_account.json"
.venv/bin/python -m src.pipeline
```

Writes are **idempotent**: local CSVs upsert by `record_id`, and each Google Sheet tab refreshes cleanly from the canonical upserted table without creating duplicate rows.

---

## Key Assumptions & Data Handling

- **Offline privacy:** All PDF parsing and Tesseract OCR run strictly locally; no bank statements or email contents are sent to any external API.
- **Receiving accounts vs. payers:** Headers such as `Northgate Capital`, `Silvermoor Capital`, `Sample Yards Capital`, etc., are treated as our receiving accounts, never as builders.
- **Raw inputs excluded:** Source mail and attachment PDFs are kept out of version control for privacy and placed locally under `inputs/mails/` and `inputs/attachments/` when reproducing runs.
- **Audit trail:** Every OCR'd page's raw Tesseract output is saved to `data/ocr_audit/`, and every Review row gets a visual crop in `data/review_crops/`.
- **Amounts & TDS:** For Payment Advices (`Test 16`), **Net amount paid** (actual bank credit after 5% TDS deduction) is recorded, with gross amount noted for audit.
- **Currencies:** `AED`, `AUD`, `SGD`, and `INR` are preserved verbatim and never summed across currencies.
- **Reversals & ambiguity:** When a credit is reversed on a later date (`Test 20` Lumivara `PLMVN62026121910485`), the credit is routed to `review` (`reversed_on_statement`) rather than silently deleted, so operations can confirm net-zero accounting.
