"""Idempotent output writer: local CSV mirror of the 5 Google Sheets tabs + optional Sheets API."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Optional

from src.config import (
    ENABLE_GOOGLE_SHEETS,
    EXCLUDED_COLUMNS,
    GOOGLE_SERVICE_ACCOUNT_JSON,
    GOOGLE_SHEET_ID,
    OUTPUTS_DIR,
    PAYMENT_COLUMNS,
    REVIEW_EXTRA_COLUMNS,
)
from src.models import AuditEvent, PaymentRecord
from src.normalize import BuilderMatcher

REVIEW_COLUMNS = PAYMENT_COLUMNS + REVIEW_EXTRA_COLUMNS
LOG_COLUMNS = ["timestamp", "event_type", "source_test", "source_file", "details"]
ALIAS_COLUMNS = ["canonical_builder", "aliases"]


def _upsert_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]], key_field: str) -> tuple[int, int]:
    """Idempotently upsert rows into a CSV file keyed by `key_field`.

    Returns (total_rows_written, new_or_updated_count).
    Re-running the pipeline with the same inputs will NOT create duplicate rows.
    """
    existing: dict[str, dict[str, str]] = {}
    order: list[str] = []
    if path.exists() and key_field:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                k = row.get(key_field, "")
                if k:
                    existing[k] = row
                    order.append(k)

    updated = 0
    for r in rows:
        k = r.get(key_field, "")
        if not k:
            continue
        if k not in existing:
            order.append(k)
            updated += 1
        elif existing[k] != r:
            updated += 1
        existing[k] = r

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for k in order:
            writer.writerow({col: existing[k].get(col, "") for col in fieldnames})

    return len(order), updated


def _write_csv_fresh(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({col: r.get(col, "") for col in fieldnames})
    return len(rows)


def _append_log_csv(path: Path, events: list[AuditEvent]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_COLUMNS)
        if not exists:
            writer.writeheader()
        for ev in events:
            writer.writerow(
                {
                    "timestamp": ev.timestamp,
                    "event_type": ev.event_type,
                    "source_test": ev.source_test,
                    "source_file": ev.source_file,
                    "details": ev.details,
                }
            )
    return len(events)


def write_local_sheets_csv(
    records: list[PaymentRecord],
    events: list[AuditEvent],
    matcher: BuilderMatcher,
    out_dir: Path = OUTPUTS_DIR,
    fresh_state: bool = False,
) -> dict[str, int]:
    """Write the 5 tabs locally as CSVs mirroring the Google Sheets structure."""
    payments = [r.to_payment_dict() for r in records if r.status == "accepted"]
    reviews = [r.to_review_dict() for r in records if r.status == "review"]
    excluded = [r.to_excluded_dict() for r in records if r.status == "rejected"]
    aliases = [
        {"canonical_builder": c, "aliases": "; ".join(a)}
        for c, a in sorted(matcher.canonical_to_aliases.items())
    ]

    if fresh_state:
        n_pay = _write_csv_fresh(out_dir / "Payments.csv", PAYMENT_COLUMNS, payments)
        n_rev = _write_csv_fresh(out_dir / "Review.csv", REVIEW_COLUMNS, reviews)
        n_exc = _write_csv_fresh(out_dir / "Excluded.csv", EXCLUDED_COLUMNS, excluded)
        n_log = _write_csv_fresh(
            out_dir / "Log.csv",
            LOG_COLUMNS,
            [
                {
                    "timestamp": e.timestamp,
                    "event_type": e.event_type,
                    "source_test": e.source_test,
                    "source_file": e.source_file,
                    "details": e.details,
                }
                for e in events
            ],
        )
    else:
        # Idempotent upsert mode: re-running does NOT duplicate rows!
        n_pay, _ = _upsert_csv(out_dir / "Payments.csv", PAYMENT_COLUMNS, payments, "record_id")
        n_rev, _ = _upsert_csv(out_dir / "Review.csv", REVIEW_COLUMNS, reviews, "record_id")
        n_exc, _ = _upsert_csv(out_dir / "Excluded.csv", EXCLUDED_COLUMNS, excluded, "record_id")
        n_log = _append_log_csv(out_dir / "Log.csv", events)

    n_ali = _write_csv_fresh(out_dir / "Builder_Aliases.csv", ALIAS_COLUMNS, aliases)

    return {
        "Payments": n_pay,
        "Review": n_rev,
        "Excluded": n_exc,
        "Log": n_log,
        "Builder_Aliases": n_ali,
    }


def sync_to_google_sheets(
    out_dir: Path = OUTPUTS_DIR,
    sheet_id: Optional[str] = None,
    creds_json_path: Optional[str] = None,
) -> bool:
    """Optional Google Sheets API sync using a service account (behind ENABLE_GOOGLE_SHEETS flag).

    Requires:
      1. Google Cloud project with Google Sheets API enabled.
      2. Service account JSON key saved locally (never committed to git).
      3. Target Google Sheet shared with the service account email as Editor.
      4. Env vars:
         ENABLE_GOOGLE_SHEETS=true
         GOOGLE_SHEET_ID=<spreadsheet_id>
         GOOGLE_SERVICE_ACCOUNT_JSON=/path/to/service_account.json
    """
    if not ENABLE_GOOGLE_SHEETS:
        return False

    sheet_id = sheet_id or GOOGLE_SHEET_ID
    creds_json_path = creds_json_path or GOOGLE_SERVICE_ACCOUNT_JSON
    if not sheet_id or not creds_json_path:
        raise ValueError(
            "ENABLE_GOOGLE_SHEETS=true requires GOOGLE_SHEET_ID and GOOGLE_SERVICE_ACCOUNT_JSON."
        )

    import gspread
    from google.oauth2.service_account import Credentials

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_file(creds_json_path, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(sheet_id)

    tab_files = {
        "Payments": out_dir / "Payments.csv",
        "Review": out_dir / "Review.csv",
        "Excluded": out_dir / "Excluded.csv",
        "Log": out_dir / "Log.csv",
        "Builder_Aliases": out_dir / "Builder_Aliases.csv",
    }

    for tab_name, csv_path in tab_files.items():
        if not csv_path.exists():
            continue
        with open(csv_path, newline="", encoding="utf-8") as f:
            data = list(csv.reader(f))
        try:
            ws = sh.worksheet(tab_name)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=tab_name, rows=max(len(data) + 10, 50), cols=max(len(data[0]) + 2, 20))
        # Idempotent full-tab refresh from the already-upserted canonical CSV
        ws.clear()
        ws.update(values=data, range_name="A1")
    return True
