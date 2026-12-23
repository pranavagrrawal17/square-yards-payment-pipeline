"""PDF ingestion: extract mail bodies with `pdftotext -layout`, strip Gmail chrome, extract embedded images."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

import pymupdf

from src.config import EXTRACTED_IMAGES_DIR, PDFTOTEXT_BIN
from src.normalize import parse_date


@dataclass
class MailDocument:
    source_test: str
    source_file: str
    path: Path
    subject: str
    sent_date: Optional[date]
    body_text: str
    raw_text: str
    embedded_images: list[Path]
    attachment_names: list[str]


_GMAIL_FOOTER_PATTERNS = [
    re.compile(r"^\s*\d{2}/\d{2}/\d{4},\s*\d{2}:\d{2}\s+Gmail\s*-\s*.*$", re.MULTILINE),
    re.compile(r"^\s*https://mail\.google\.com/mail/.*$", re.MULTILINE),
    re.compile(r"^\s*\d+/\d+\s*$", re.MULTILINE),
]

_DISCLAIMER_START_RE = re.compile(
    r"^\s*(?:Sample data for a practice project\.|Fraud Warning:|Discount Policy:|Cash Demand Warning:|Confidentiality:)",
    re.IGNORECASE,
)

_SEND_DATE_RE = re.compile(
    r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+([A-Za-z]{3})\s+(\d{1,2}),\s+(\d{4})",
    re.MULTILINE,
)

_MONTH_NUM = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def extract_pdf_layout_text(pdf_path: Path) -> str:
    """Run `pdftotext -layout` to preserve column positions from Gmail-printed PDFs."""
    proc = subprocess.run(
        [PDFTOTEXT_BIN, "-layout", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def extract_test_number(filename: str, subject: str = "") -> str:
    m = re.search(r"\[TEST\s*(\d{1,2})\]", subject, re.IGNORECASE)
    if m:
        return f"TEST {int(m.group(1)):02d}"
    m = re.search(r"(\d{1,2})", filename)
    if m:
        return f"TEST {int(m.group(1)):02d}"
    return "UNKNOWN"


def strip_gmail_chrome(raw_text: str) -> tuple[str, str, Optional[date], list[str]]:
    """Remove Gmail headers, page footers, sender signature, and corporate disclaimer.

    Returns (subject, clean_body, sent_date, attachment_names).
    """
    # Normalize form-feeds (page breaks from pdftotext)
    text = raw_text.replace("\f", "\n")

    # Strip per-page Gmail print footers (timestamp, URL, page number)
    for pat in _GMAIL_FOOTER_PATTERNS:
        text = pat.sub("", text)

    lines = text.splitlines()

    # Extract subject line (usually line after recipient header)
    subject = ""
    sent_date: Optional[date] = None
    header_end_idx = 0
    for i, ln in enumerate(lines[:20]):
        s = ln.strip()
        if not subject and re.search(r"\[TEST\s*\d{1,2}\]", s, re.IGNORECASE):
            subject = re.sub(r"\s+\d+\s+messages?$", "", s, flags=re.IGNORECASE).strip()
        m_dt = _SEND_DATE_RE.search(s)
        if m_dt:
            mo = _MONTH_NUM.get(m_dt.group(1).lower())
            if mo:
                sent_date = date(int(m_dt.group(3)), mo, int(m_dt.group(2)))
        if s.startswith("Bcc:") or s.startswith("To:"):
            header_end_idx = i + 1

    body_lines = lines[header_end_idx:]

    # Extract attachment names listed after disclaimer if present
    attachment_names: list[str] = []
    for ln in body_lines:
        s = ln.strip()
        if re.fullmatch(r".+\.pdf", s, re.IGNORECASE):
            attachment_names.append(s)

    # Cut at the disclaimer footer (keep quoted mail block if it appears BEFORE disclaimer)
    cut_idx = len(body_lines)
    for i, ln in enumerate(body_lines):
        if _DISCLAIMER_START_RE.match(ln):
            cut_idx = i
            break
    body_lines = body_lines[:cut_idx]

    # Trim trailing "Regards, / Prachi" sender block (only at very end of body)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()
    if len(body_lines) >= 2 and re.match(r"^\s*(?:Prachi|Thanks|Best)\s*$", body_lines[-1]):
        if re.match(r"^\s*(?:Regards|Thanks|Best),?\s*$", body_lines[-2], re.IGNORECASE):
            body_lines = body_lines[:-2]
    elif body_lines and re.match(r"^\s*(?:Regards|Best regards),?\s*$", body_lines[-1], re.IGNORECASE):
        body_lines = body_lines[:-1]

    # Remove empty leading/trailing lines
    clean_body = "\n".join(body_lines).strip()
    return subject, clean_body, sent_date, attachment_names


def extract_embedded_images(pdf_path: Path, source_test: str, min_width: int = 400) -> list[Path]:
    """Extract large embedded content images (ignoring small Gmail logos)."""
    EXTRACTED_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    doc = pymupdf.open(str(pdf_path))
    test_slug = source_test.lower().replace(" ", "")
    for pno, page in enumerate(doc, start=1):
        for idx, info in enumerate(page.get_images(full=True), start=1):
            xref = info[0]
            base = doc.extract_image(xref)
            if base.get("width", 0) < min_width:
                continue
            ext = base.get("ext", "png")
            out = EXTRACTED_IMAGES_DIR / f"{test_slug}_p{pno}_img{idx}.{ext}"
            out.write_bytes(base["image"])
            saved.append(out)
    doc.close()
    return saved


def load_mail(pdf_path: Path) -> MailDocument:
    """Ingest one Gmail-printed PDF into a structured MailDocument."""
    raw = extract_pdf_layout_text(pdf_path)
    subject, clean_body, sent_date, attachment_names = strip_gmail_chrome(raw)
    source_test = extract_test_number(pdf_path.name, subject)
    # Only extract embedded screenshots for mail-body tests with screenshots (e.g. Test 08).
    # For Tests 09-20 the embedded images are Gmail attachment thumbnails, not data tables.
    m_num = re.search(r"(\d+)", source_test)
    tnum = int(m_num.group(1)) if m_num else 0
    embedded = extract_embedded_images(pdf_path, source_test) if tnum <= 8 else []
    return MailDocument(
        source_test=source_test,
        source_file=pdf_path.name,
        path=pdf_path,
        subject=subject,
        sent_date=sent_date,
        body_text=clean_body,
        raw_text=raw,
        embedded_images=embedded,
        attachment_names=attachment_names,
    )
