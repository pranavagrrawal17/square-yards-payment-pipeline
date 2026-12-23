"""Direct read-only email connector for pulling builder payment emails & attachments.

Supports two production backends (selected via MAIL_PROVIDER env var):
  1. `imap` (default): Connects to Gmail/Workspace over IMAPS (imap.gmail.com:993)
     using an App Password (simplest setup, zero GCP project needed).
  2. `gmail_api`: Connects via the official Gmail REST API using read-only OAuth2
     scope (`https://www.googleapis.com/auth/gmail.readonly`).

Design guarantees:
  - Strictly read-only (uses `readonly=True` / `gmail.readonly`). Never modifies or deletes mail.
  - Idempotent: records processed `Message-ID` / Gmail IDs in `data/processed_messages.json`
    so re-running never re-downloads or re-processes the same email.
  - Saves attachments directly into `inputs/attachments/` and prints/writes email bodies
    into `inputs/mails_fetched/` (plus extracts inline screenshots for OCR).
"""
from __future__ import annotations

import base64
import email
import email.policy
import imaplib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from src.config import (
    ATTACHMENTS_DIR,
    DATA_DIR,
    ENABLE_MAIL_CONNECTOR,
    GMAIL_OAUTH_CREDENTIALS_JSON,
    GMAIL_OAUTH_TOKEN_JSON,
    IMAP_APP_PASSWORD,
    IMAP_HOST,
    IMAP_MAILBOX,
    IMAP_USER,
    MAIL_SEARCH_QUERY,
    MAILS_FETCHED_DIR,
    MAIL_PROVIDER,
)

STATE_PATH = DATA_DIR / "processed_messages.json"


@dataclass
class FetchedEmail:
    message_id: str
    subject: str
    sender: str
    date_header: str
    body_text_path: Path
    attachment_paths: list[Path] = field(default_factory=list)
    inline_image_paths: list[Path] = field(default_factory=list)


def _safe_filename(name: str, fallback: str = "attachment.pdf") -> str:
    clean = re.sub(r"[^A-Za-z0-9._\- ]+", "_", (name or "").strip())
    clean = re.sub(r"\s+", "_", clean).strip("._")
    return clean or fallback


def _load_processed_ids(state_path: Path = STATE_PATH) -> set[str]:
    if not state_path.exists():
        return set()
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return set(data.get("processed_ids", []))
    except Exception:
        return set()


def _save_processed_ids(ids: set[str], state_path: Path = STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "processed_ids": sorted(ids),
    }
    state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _strip_html_to_text(html: str) -> str:
    """Minimal dependency-free HTML -> readable plain text converter preserving table rows."""
    t = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", html)
    t = re.sub(r"(?i)</(td|th)\s*>", "  |  ", t)
    t = re.sub(r"(?i)</(tr|p|div|li|br|h[1-6])\s*/?>", "\n", t)
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    # Decode common HTML entities
    import html as _html_mod
    t = _html_mod.unescape(t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def save_mime_message(
    msg: EmailMessage,
    out_mail_dir: Path = MAILS_FETCHED_DIR,
    out_attach_dir: Path = ATTACHMENTS_DIR,
    fallback_id: str = "",
) -> FetchedEmail:
    """Extract body text, PDF attachments, and inline images from a standard MIME message."""
    out_mail_dir.mkdir(parents=True, exist_ok=True)
    out_attach_dir.mkdir(parents=True, exist_ok=True)

    msg_id = (msg.get("Message-ID") or fallback_id or f"msg_{datetime.now(timezone.utc).timestamp()}").strip()
    subject = str(msg.get("Subject") or "(no subject)").strip()
    sender = str(msg.get("From") or "").strip()
    date_hdr = str(msg.get("Date") or "").strip()

    slug = _safe_filename(subject[:60], fallback="mail")
    id_hash = re.sub(r"[^A-Za-z0-9]", "", msg_id)[-10:] or "id"
    prefix = f"{slug}_{id_hash}"

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attach_paths: list[Path] = []
    inline_paths: list[Path] = []

    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "").lower()
        disp = str(part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""

        # 1. PDF attachments -> inputs/attachments/
        if ctype == "application/pdf" or (filename and filename.lower().endswith(".pdf")):
            fname = _safe_filename(filename or f"{prefix}_att.pdf", fallback=f"{prefix}_att.pdf")
            target = out_attach_dir / fname
            target.write_bytes(payload)
            attach_paths.append(target)
            continue

        # 2. Inline content images (e.g., pasted bank statement screenshot like Test 08)
        if ctype.startswith("image/") and len(payload) >= 10_000:
            ext = ctype.split("/", 1)[1].replace("jpeg", "jpg")
            fname = _safe_filename(filename or f"{prefix}_inline.{ext}", fallback=f"{prefix}_inline.{ext}")
            target = out_mail_dir / fname
            target.write_bytes(payload)
            inline_paths.append(target)
            continue

        # 3. Body text (skip attachment text files)
        if disp != "attachment":
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)

    body_text = "\n\n".join(plain_parts).strip()
    if not body_text and html_parts:
        body_text = "\n\n".join(_strip_html_to_text(h) for h in html_parts).strip()

    # Save structured envelope + body text for audit and extraction
    envelope = (
        f"Message-ID: {msg_id}\n"
        f"Subject: {subject}\n"
        f"From: {sender}\n"
        f"Date: {date_hdr}\n"
        f"Attachments: {', '.join(p.name for p in attach_paths)}\n"
        f"---\n"
        f"{body_text}\n"
    )
    body_path = out_mail_dir / f"{prefix}.txt"
    body_path.write_text(envelope, encoding="utf-8")

    return FetchedEmail(
        message_id=msg_id,
        subject=subject,
        sender=sender,
        date_header=date_hdr,
        body_text_path=body_path,
        attachment_paths=attach_paths,
        inline_image_paths=inline_paths,
    )


def fetch_via_imap(
    host: str = IMAP_HOST,
    user: str = IMAP_USER,
    password: str = IMAP_APP_PASSWORD,
    mailbox: str = IMAP_MAILBOX,
    search_query: str = MAIL_SEARCH_QUERY,
    state_path: Path = STATE_PATH,
) -> list[FetchedEmail]:
    """Read matching emails from Gmail/Workspace over IMAPS (strictly read-only)."""
    if not user or not password:
        raise ValueError(
            "IMAP connector requires IMAP_USER and IMAP_APP_PASSWORD env vars "
            "(for Gmail, generate an App Password under Google Account -> Security)."
        )

    processed = _load_processed_ids(state_path)
    fetched: list[FetchedEmail] = []

    with imaplib.IMAP4_SSL(host, 993) as client:
        client.login(user, password)
        client.select(mailbox, readonly=True)  # NEVER alters \Seen flags or deletes mail

        # Translate simple subject search query (e.g. 'SUBJECT "[TEST"')
        criteria = search_query if search_query.upper().startswith(("ALL", "SUBJECT", "FROM", "SINCE", "UNSEEN")) else f'SUBJECT "{search_query}"'
        status, data = client.search(None, criteria)
        if status != "OK" or not data or not data[0]:
            return []

        for num in data[0].split():
            st, msg_data = client.fetch(num, "(BODY.PEEK[])")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            raw_bytes = msg_data[0][1]
            msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
            msg_id = (msg.get("Message-ID") or f"imap_{num.decode()}").strip()
            if msg_id in processed:
                continue
            item = save_mime_message(msg, fallback_id=msg_id)
            fetched.append(item)
            processed.add(msg_id)

    _save_processed_ids(processed, state_path)
    return fetched


def fetch_via_gmail_api(
    credentials_json: str = GMAIL_OAUTH_CREDENTIALS_JSON,
    token_json: str = GMAIL_OAUTH_TOKEN_JSON,
    query: str = MAIL_SEARCH_QUERY,
    state_path: Path = STATE_PATH,
) -> list[FetchedEmail]:
    """Read matching emails via the official Gmail API (gmail.readonly OAuth2 scope).

    Requires optional dependencies: `pip install google-api-python-client google-auth-oauthlib`.
    """
    if not credentials_json:
        raise ValueError("Gmail API connector requires GMAIL_OAUTH_CREDENTIALS_JSON pointing to OAuth client JSON.")

    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise ImportError(
            "Install Gmail API dependencies first: pip install google-api-python-client google-auth-oauthlib"
        ) from exc

    scopes = ["https://www.googleapis.com/auth/gmail.readonly"]
    creds = None
    token_path = Path(token_json) if token_json else (DATA_DIR / "gmail_token.json")
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), scopes)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(credentials_json, scopes)
            creds = flow.run_local_server(port=0)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")

    service = build("gmail", "v1", credentials=creds)
    processed = _load_processed_ids(state_path)
    fetched: list[FetchedEmail] = []

    resp = service.users().messages().list(userId="me", q=query, maxResults=100).execute()
    for meta in resp.get("messages", []):
        gid = meta["id"]
        if gid in processed:
            continue
        raw_resp = service.users().messages().get(userId="me", id=gid, format="raw").execute()
        raw_bytes = base64.urlsafe_b64decode(raw_resp["raw"].encode("ascii"))
        msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
        item = save_mime_message(msg, fallback_id=gid)
        fetched.append(item)
        processed.add(gid)

    _save_processed_ids(processed, state_path)
    return fetched


def fetch_new_emails(force: bool = False) -> list[FetchedEmail]:
    """Entrypoint gated by ENABLE_MAIL_CONNECTOR (or explicit --fetch-mail flag)."""
    if not (ENABLE_MAIL_CONNECTOR or force):
        return []
    provider = (MAIL_PROVIDER or "imap").strip().lower()
    if provider == "gmail_api":
        return fetch_via_gmail_api()
    if provider == "imap":
        return fetch_via_imap()
    raise ValueError(f"Unsupported MAIL_PROVIDER={provider!r}. Use 'imap' or 'gmail_api'.")
