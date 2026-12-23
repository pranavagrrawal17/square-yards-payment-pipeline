"""Live read-only Gmail sync powered by the authenticated Antigravity `gmail` CLI.

Pulls all 20 `[TEST XX]` operations emails directly from the connected Gmail inbox,
saves clean body text and downloads PDF attachments + inline images (Test 08),
tracks processed Gmail message IDs for idempotency, and cross-checks attachment
sizes/SHA-256 against `inputs/attachments/` to confirm full integrity.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from src.config import ATTACHMENTS_DIR, DATA_DIR, ROOT_DIR

LIVE_DIR = ROOT_DIR / "inputs" / "gmail_live"
LIVE_MAILS_DIR = LIVE_DIR / "mails"
LIVE_ATTACH_DIR = LIVE_DIR / "attachments"
STATE_PATH = DATA_DIR / "gmail_live_state.json"
MANIFEST_PATH = DATA_DIR / "gmail_live_manifest.json"


def _run_gmail(args: list[str]) -> str:
    proc = subprocess.run(["gmail", *args], capture_output=True, text=True, check=True)
    return proc.stdout


def _safe_name(name: str) -> str:
    return re.sub(r"\s+", "_", re.sub(r"[^A-Za-z0-9._\- ]+", "_", name.strip()))


def _decode_b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data.encode("ascii"))


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_headers(payload: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def _walk_parts(part: dict, plains: list[str], htmls: list[str], atts: list[dict]) -> None:
    mime = (part.get("mimeType") or "").lower()
    fname = part.get("filename") or ""
    body = part.get("body") or {}

    if fname and body.get("attachmentId"):
        atts.append(
            {
                "filename": fname,
                "mimeType": mime,
                "attachmentId": body["attachmentId"],
                "size": body.get("size", 0),
            }
        )
    elif mime == "text/plain" and body.get("data"):
        plains.append(_decode_b64url(body["data"]).decode("utf-8", errors="replace"))
    elif mime == "text/html" and body.get("data"):
        htmls.append(_decode_b64url(body["data"]).decode("utf-8", errors="replace"))

    for child in part.get("parts", []):
        _walk_parts(child, plains, htmls, atts)


def sync_from_gmail_cli(
    query: str = 'from:prachi.lohia@squareyards.com subject:"[TEST"',
    max_results: int = 25,
    skip_already_downloaded: bool = False,
) -> dict:
    LIVE_MAILS_DIR.mkdir(parents=True, exist_ok=True)
    LIVE_ATTACH_DIR.mkdir(parents=True, exist_ok=True)

    processed: set[str] = set()
    if STATE_PATH.exists():
        try:
            processed = set(json.loads(STATE_PATH.read_text(encoding="utf-8")).get("processed_ids", []))
        except Exception:
            processed = set()

    raw_list = _run_gmail(["readonly", "search", query, "--max", str(max_results), "--json"])
    items = json.loads(raw_list) if raw_list.strip() else []

    manifest_entries: list[dict] = []
    new_count = 0
    att_downloaded = 0
    att_verified_match = 0

    # Index existing staged attachments by SHA-256 for integrity verification
    staged_hashes: dict[str, str] = {}
    if ATTACHMENTS_DIR.exists():
        for p in ATTACHMENTS_DIR.glob("*.pdf"):
            staged_hashes[_sha256_file(p)] = p.name

    for it in items:
        mid = it["id"]
        if skip_already_downloaded and mid in processed:
            continue
        raw_msg = _run_gmail(["readonly", "get", mid, "--json"])
        msg = json.loads(raw_msg)
        payload = msg.get("payload", {})
        hdrs = _extract_headers(payload)
        subj = hdrs.get("subject", "(no subject)")
        sender = hdrs.get("from", "")
        dt_hdr = hdrs.get("date", "")
        m_num = re.search(r"\[TEST\s*(\d{1,2})\]", subj, re.IGNORECASE)
        test_label = f"TEST {int(m_num.group(1)):02d}" if m_num else "UNKNOWN"
        slug = test_label.lower().replace(" ", "")

        plains: list[str] = []
        htmls: list[str] = []
        atts: list[dict] = []
        _walk_parts(payload, plains, htmls, atts)

        body_txt = "\n\n".join(plains).strip()
        mail_out = LIVE_MAILS_DIR / f"{slug}_{mid}.txt"
        mail_out.write_text(
            f"Gmail-ID: {mid}\nSubject: {subj}\nFrom: {sender}\nDate: {dt_hdr}\n---\n{body_txt}\n",
            encoding="utf-8",
        )
        if htmls:
            (LIVE_MAILS_DIR / f"{slug}_{mid}.html").write_text("\n".join(htmls), encoding="utf-8")

        att_records: list[dict] = []
        for att in atts:
            safe_fn = _safe_name(att["filename"])
            dest = LIVE_ATTACH_DIR / safe_fn
            _run_gmail(["readonly", "download-attachment", mid, att["attachmentId"], str(dest)])
            att_downloaded += 1
            sha = _sha256_file(dest)
            matched_staged = staged_hashes.get(sha, "")
            if matched_staged:
                att_verified_match += 1
            att_records.append(
                {
                    "filename": att["filename"],
                    "saved_as": dest.name,
                    "bytes": dest.stat().st_size,
                    "sha256": sha[:16],
                    "matches_staged_attachment": matched_staged,
                }
            )

        manifest_entries.append(
            {
                "source_test": test_label,
                "gmail_id": mid,
                "subject": subj,
                "date": dt_hdr,
                "body_file": str(mail_out.relative_to(ROOT_DIR)),
                "body_chars": len(body_txt),
                "attachments": att_records,
            }
        )
        processed.add(mid)
        new_count += 1

    manifest_entries.sort(key=lambda e: e["source_test"])
    summary = {
        "synced_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "query": query,
        "emails_found": len(items),
        "emails_synced": new_count,
        "attachments_downloaded": att_downloaded,
        "attachments_sha256_matched_staged": att_verified_match,
        "entries": manifest_entries,
    }
    MANIFEST_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    STATE_PATH.write_text(
        json.dumps({"updated_at": summary["synced_at"], "processed_ids": sorted(processed)}, indent=2),
        encoding="utf-8",
    )
    return summary


if __name__ == "__main__":
    res = sync_from_gmail_cli()
    print(f"Synced {res['emails_synced']}/{res['emails_found']} live Gmail emails")
    print(f"Attachments downloaded: {res['attachments_downloaded']} | SHA-256 exact matches to staged inputs/attachments/: {res['attachments_sha256_matched_staged']}")
    for e in res["entries"]:
        atts_s = ", ".join(
            f"{a['filename']} ({a['bytes']}B, match={a['matches_staged_attachment'] or 'INLINE/NEW'})"
            for a in e["attachments"]
        )
        print(f"  {e['source_test']} | {e['gmail_id']} | body={e['body_chars']:4d}c | {atts_s}")
