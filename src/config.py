"""Central configuration for the builder payment extraction pipeline."""
from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

# Input directories (staged from sq/ and abc/ preserving originals untouched)
MAILS_DIR = ROOT_DIR / "inputs" / "mails"
MAILS_FETCHED_DIR = ROOT_DIR / "inputs" / "mails_fetched"
ATTACHMENTS_DIR = ROOT_DIR / "inputs" / "attachments"

# Working & audit directories
DATA_DIR = ROOT_DIR / "data"
OCR_AUDIT_DIR = DATA_DIR / "ocr_audit"
EXTRACTED_IMAGES_DIR = DATA_DIR / "extracted_images"
RENDERED_PAGES_DIR = DATA_DIR / "rendered_pages"
REVIEW_CROPS_DIR = DATA_DIR / "review_crops"
BUILDER_MASTER_PATH = DATA_DIR / "builder_master.csv"

# Output & evaluation directories
OUTPUTS_DIR = ROOT_DIR / "outputs"
LABELS_DIR = ROOT_DIR / "labels"
REPORTS_DIR = ROOT_DIR / "reports"

# Exact output schema specified by assessment
PAYMENT_COLUMNS = [
    "record_id",
    "source_test",
    "source_file",
    "page",
    "value_date",
    "builder_raw",
    "builder_canonical",
    "amount",
    "currency",
    "direction",
    "receiving_account",
    "bank_reference",
    "invoice_refs",
    "status",
    "flags",
    "extraction_method",
    "confidence",
    "processed_at",
]

REVIEW_EXTRA_COLUMNS = ["crop_path", "notes", "provenance"]
EXCLUDED_COLUMNS = [
    "record_id",
    "source_test",
    "source_file",
    "page",
    "value_date",
    "builder_raw",
    "builder_canonical",
    "amount",
    "currency",
    "direction",
    "receiving_account",
    "bank_reference",
    "invoice_refs",
    "status",
    "reason",
    "flags",
    "extraction_method",
    "raw_text",
    "processed_at",
]

# Fuzzy builder-matching thresholds (RapidFuzz token_set_ratio / partial_ratio)
BUILDER_MATCH_AUTO_THRESHOLD = 88.0
BUILDER_MATCH_REVIEW_THRESHOLD = 70.0

# OCR settings
OCR_DPI = 300
OCR_PSM = 6
MIN_OCR_TEXT_CHARS_NONBLANK = 40
MIN_OCR_CONF_READABLE = 45.0

# Optional Google Sheets integration (disabled by default for offline runs)
ENABLE_GOOGLE_SHEETS = os.getenv("ENABLE_GOOGLE_SHEETS", "false").lower() in {"1", "true", "yes"}
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "")
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")

# Optional live Email Connector (read-only IMAP or Gmail API; disabled by default for offline runs)
ENABLE_MAIL_CONNECTOR = os.getenv("ENABLE_MAIL_CONNECTOR", "false").lower() in {"1", "true", "yes"}
MAIL_PROVIDER = os.getenv("MAIL_PROVIDER", "imap")  # "imap" | "gmail_api"
IMAP_HOST = os.getenv("IMAP_HOST", "imap.gmail.com")
IMAP_MAILBOX = os.getenv("IMAP_MAILBOX", "INBOX")
IMAP_USER = os.getenv("IMAP_USER", "")
IMAP_APP_PASSWORD = os.getenv("IMAP_APP_PASSWORD", "")
MAIL_SEARCH_QUERY = os.getenv("MAIL_SEARCH_QUERY", 'SUBJECT "[TEST"')
GMAIL_OAUTH_CREDENTIALS_JSON = os.getenv("GMAIL_OAUTH_CREDENTIALS_JSON", "")
GMAIL_OAUTH_TOKEN_JSON = os.getenv("GMAIL_OAUTH_TOKEN_JSON", "")

# Tool binaries (fall back to /opt/homebrew/bin if not on PATH)
def find_binary(name: str) -> str:
    import shutil
    found = shutil.which(name)
    if found:
        return found
    for candidate in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if os.path.exists(candidate):
            return candidate
    return name

PDFTOTEXT_BIN = find_binary("pdftotext")
PDFIMAGES_BIN = find_binary("pdfimages")
PDFTOPPM_BIN = find_binary("pdftoppm")
TESSERACT_BIN = find_binary("tesseract")

# Mapping from attachment PDF filename -> (source_test, receiving_account_hint, doc_type)
ATTACHMENT_METADATA = {
    "Meridian_Capital_11-12-2026.pdf": ("TEST 09", "Meridian Capital", "bank_statement"),
    "Silvermoor_Capital_06-12Dec.pdf": ("TEST 10", "Silvermoor Capital", "bank_statement"),
    "IMG_20261213_104512.pdf": ("TEST 11", "Northgate Consulting", "bank_statement_photo"),
    "Meridian_stmt_rescan.pdf": ("TEST 12", "Meridian Capital", "bank_statement_rescan"),
    "scan0042.pdf": ("TEST 12", "Quayside Dotcom", "bank_statement"),
    "Eastmere_Capital_14-12-2026.pdf": ("TEST 13", "Eastmere Capital", "bank_statement"),
    "Crescent_Gulf_Dubai_Dec.pdf": ("TEST 13", "Crescent Gulf Dubai", "bank_statement_fx"),
    "Lotusfield_combined.pdf": ("TEST 14", "Lotusfield Combined", "bank_statement_combined"),
    "EASTMERE_PRINT.pdf": ("TEST 15", "Eastmere Consulting", "bank_statement_old"),
    "Payment_advices_16_Dec.pdf": ("TEST 16", "Stonecrest Capital", "payment_advice"),
    "Deltanova_Capital_17Dec.pdf": ("TEST 17", "Deltanova Capital", "bank_statement_cd"),
    "Harbourline_full_set.pdf": ("TEST 18", "Harbourline Consulting", "bank_statement"),
    "Cheque_register.pdf": ("TEST 19", "Stonecrest Interiors", "cheque_register"),
    "Silvermoor_Capital_revised.pdf": ("TEST 20", "Silvermoor Capital", "bank_statement_revised"),
}
