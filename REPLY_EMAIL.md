Subject: Re: [Take-Home Assessment] Automated Builder Payment Extraction Pipeline

Hi Prachi,

Here is my solution for automating builder payment extraction from emails and scanned PDFs into Google Sheets (100% offline OCR, auditable, idempotent).

**GitHub Repo:** https://github.com/pranavagrrawal17/square-yards-payment-pipeline

**Results (20 mails, 14 scanned PDFs / 22 pages):**
- Accepted rows (`Payments.csv`): **229**. On the labelled ground truth, **0 accepted rows were wrong**.
  - INR `149,159,391.04` (214) | AED `3,665,337.64` (6) | AUD `115,533.15` (5) | SGD `2,024,676.21` (4)
- Overall: **9 expected rows were not captured** by the pipeline, and the scanned `amount` field has **10 false positives** (all 10 held in `Review.csv`). See `reports/evaluation.md` for the full list.
- Review rows (`Review.csv`): **107**. Excluded rows (`Excluded.csv`): **166**.
- Traps: **18/18 passed** | Unit tests: **25/25 passed** (see `labels/README.md` regarding ground-truth label provenance).
- **Monitoring Dashboard (`dashboard/index.html`):** Built an offline interactive dashboard to track KPIs, currency totals, test-wise breakdowns, running-balance/total checks, searchable `Payments`/`Review`/`Excluded`/`Log`/`Builder Aliases` tabs, and clickable source-image crops (`Inspect crop`) for every flagged Review row.
- **Also Included:** Full evaluation (`reports/evaluation.md`), limitations (`LIMITATIONS.md`), and optional Gmail + Google Sheets connectors (`README.md`).

**Quick Run:** `python -m src.pipeline --fresh` (or `--fetch-mail --include-live-bodies --fresh` with your IMAP/Gmail API env vars; sample PDFs are gitignored for privacy).

**3 quick clarifying questions before production:**
1. Is there an authoritative **builder master list** (including SPV/project-company aliases)? `Pellorin Buildcon` and `Dunmarrow Ventures` weren't in Test 01's table and were held in Review.
2. What is the expected **bank reference / UTR format** per bank (including international banks) so we can tighten OCR validation?
3. Is every receipt expected in **INR**, or should `AED`/`AUD`/`SGD` stay in separate tabs (or convert via an FX rate table)?

Happy to walk through the code or dashboard anytime.

Best regards,
Pranav
