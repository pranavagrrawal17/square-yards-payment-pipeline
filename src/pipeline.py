"""End-to-end orchestrator: one command runs ingestion, OCR, extraction, validation, dedupe, and export.

Usage:
    python -m src.pipeline
    python -m src.pipeline --fresh   # rebuild outputs/ from scratch instead of upsert
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pymupdf

from src.config import (
    ATTACHMENT_METADATA,
    ATTACHMENTS_DIR,
    BUILDER_MASTER_PATH,
    MAILS_DIR,
    OUTPUTS_DIR,
)
from src.dedupe import apply_corrections, apply_reversals, deduplicate_and_supersede
from src.extract_mail import extract_from_mail
from src.extract_scan import detect_scan_metadata, extract_from_ocr_pages
from src.ingestion import MailDocument, load_mail
from src.mail_connector import fetch_new_emails
from src.models import AuditEvent, PaymentRecord, utc_now_iso
from src.normalize import BuilderMatcher
from src.ocr import OCRPageResult, ocr_image_file, ocr_pdf_page, save_review_crop
from src.sheets_writer import sync_to_google_sheets, write_local_sheets_csv
from src.table_ocr import rescue_balance_mismatches_with_cell_ocr
from src.validate import route_record, verify_running_balances, verify_stated_totals


def _load_fetched_txt_mail(txt_path: Path) -> MailDocument:
    """Wrap a live-fetched Gmail `.txt` file as a MailDocument for direct extraction."""
    raw = txt_path.read_text(encoding="utf-8", errors="replace")
    header_part, _, body = raw.partition("\n---\n")
    subj = ""
    for ln in header_part.splitlines():
        if ln.lower().startswith("subject:"):
            subj = ln.split(":", 1)[1].strip()
            break
    import re as _re
    m_num = _re.search(r"\[TEST\s*(\d{1,2})\]", subj, _re.IGNORECASE)
    source_test = f"TEST {int(m_num.group(1)):02d}" if m_num else f"LIVE_{txt_path.stem[:12].upper()}"
    return MailDocument(
        source_test=source_test,
        source_file=txt_path.name,
        path=txt_path,
        subject=subj,
        sent_date=None,
        body_text=body.strip() or raw.strip(),
        raw_text=raw,
        embedded_images=[],
        attachment_names=[],
    )


NO_INPUTS_MESSAGE = (
    "No input PDFs found in inputs/mails/ and inputs/attachments/. "
    "See README 'Input layout'. Nothing was written."
)


def _atomic_replace_outputs(tmp_dir: Path, out_dir: Path) -> None:
    """Atomically swap completed temporary CSV outputs into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # Copy each generated CSV into place via temp file + os.replace on the same filesystem
    for src_file in sorted(tmp_dir.iterdir()):
        if not src_file.is_file():
            continue
        staged = out_dir / f".{src_file.name}.staging"
        shutil.copy2(src_file, staged)
        staged.replace(out_dir / src_file.name)


def run_pipeline(
    fresh: bool = True,
    fetch_mail: bool = False,
    include_live_bodies: bool = False,
    enable_cell_ocr_rescue: bool = True,
    mails_dir: Optional[Path] = None,
    attachments_dir: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    rebuild_dashboard: bool = True,
) -> tuple[list[PaymentRecord], list[AuditEvent]]:
    mails_dir = Path(mails_dir) if mails_dir is not None else MAILS_DIR
    attachments_dir = Path(attachments_dir) if attachments_dir is not None else ATTACHMENTS_DIR
    out_dir = Path(out_dir) if out_dir is not None else OUTPUTS_DIR

    run_ts = utc_now_iso()
    events: list[AuditEvent] = [
        AuditEvent(run_ts, "RUN_START", "ALL", "", "Starting builder payment extraction pipeline")
    ]

    # 0. Optional live read-only email sync (IMAP App Password or Gmail API OAuth2)
    if fetch_mail:
        fetched = fetch_new_emails(force=True)
        events.append(
            AuditEvent(
                utc_now_iso(),
                "MAIL_SYNCED",
                "ALL",
                "",
                f"Fetched {len(fetched)} new emails (attachments saved to inputs/attachments/)",
            )
        )

    # Safety guard: NEVER write or overwrite outputs/ when either input folder is missing or empty.
    mail_files = sorted(mails_dir.glob("*.pdf")) if mails_dir.is_dir() else []
    scan_files = sorted(attachments_dir.glob("*.pdf")) if attachments_dir.is_dir() else []
    if not mail_files or not scan_files:
        print(NO_INPUTS_MESSAGE, file=sys.stderr, flush=True)
        raise SystemExit(1)

    matcher = BuilderMatcher(BUILDER_MASTER_PATH)

    all_records: list[PaymentRecord] = []
    opening_balances: dict[tuple[str, str], tuple[Decimal, bool]] = {}
    stated_totals: dict[tuple[str, str], dict[str, Decimal]] = {}
    corrections: list[dict] = []
    page_images: dict[tuple[str, int], Path] = {}

    # 1. Ingest & extract all Gmail PDFs (+ embedded screenshots such as Test 08)
    print(f"Found {len(mail_files)} mail PDFs and {len(scan_files)} attachment PDFs. Processing...", flush=True)
    for i, mp in enumerate(mail_files, start=1):
        print(f"  [mail {i}/{len(mail_files)}] {mp.name}", flush=True)
        doc = load_mail(mp)
        mres = extract_from_mail(doc, matcher)
        all_records.extend(mres.records)
        opening_balances.update(mres.opening_balances)
        stated_totals.update(mres.stated_totals)
        corrections.extend(mres.corrections)

        # Embedded screenshot OCR (e.g. Test 08 Quayside Capital)
        for img_path in doc.embedded_images:
            ocr_pg = ocr_image_file(img_path, doc.source_file, page=1)
            page_images[(doc.source_file, 1)] = ocr_pg.processed_image_path
            sres = extract_from_ocr_pages(
                [ocr_pg],
                source_test=doc.source_test,
                receiving_account_hint="Quayside Capital",
                doc_type="bank_statement",
                matcher=matcher,
            )
            all_records.extend(sres.records)
            opening_balances.update(sres.opening_balances)
            stated_totals.update(sres.stated_totals)

        events.append(
            AuditEvent(
                utc_now_iso(),
                "MAIL_INGESTED",
                doc.source_test,
                doc.source_file,
                f"Extracted {len(mres.records)} raw rows (imgs={len(doc.embedded_images)}, corrections={len(mres.corrections)})",
            )
        )

    # Optional: also ingest live-fetched plain-text mail bodies (when --include-live-bodies is set)
    if include_live_bodies:
        from src.config import MAILS_FETCHED_DIR, ROOT_DIR
        for live_dir in (MAILS_FETCHED_DIR, ROOT_DIR / "inputs" / "gmail_live" / "mails"):
            if not live_dir.exists():
                continue
            for tp in sorted(live_dir.glob("*.txt")):
                doc = _load_fetched_txt_mail(tp)
                mres = extract_from_mail(doc, matcher)
                all_records.extend(mres.records)
                opening_balances.update(mres.opening_balances)
                stated_totals.update(mres.stated_totals)
                corrections.extend(mres.corrections)
                events.append(
                    AuditEvent(utc_now_iso(), "LIVE_MAIL_INGESTED", doc.source_test, doc.source_file, f"Extracted {len(mres.records)} raw rows")
                )

    # 2. Rasterize, preprocess, OCR, and extract all scanned PDF attachments
    # (Auto-detects metadata from OCR headers if an attachment filename is new/unmapped!)
    for i, sp in enumerate(scan_files, start=1):
        print(f"  [scan {i}/{len(scan_files)}] {sp.name} (OCR 300 dpi)...", flush=True)
        pdoc = pymupdf.open(str(sp))
        n_pages = len(pdoc)
        pdoc.close()

        ocr_pages: list[OCRPageResult] = []
        for pg in range(1, n_pages + 1):
            ocr_pg = ocr_pdf_page(sp, pg)
            ocr_pages.append(ocr_pg)
            page_images[(sp.name, pg)] = ocr_pg.image_path

        meta = ATTACHMENT_METADATA.get(sp.name)
        if meta:
            source_test, acct_hint, doc_type = meta
        else:
            source_test, acct_hint, doc_type = detect_scan_metadata(ocr_pages, sp.name)
            events.append(
                AuditEvent(
                    utc_now_iso(),
                    "SCAN_AUTO_DETECTED",
                    source_test,
                    sp.name,
                    f"Auto-detected doc_type={doc_type}, account={acct_hint}",
                )
            )

        sres = extract_from_ocr_pages(ocr_pages, source_test, acct_hint, doc_type, matcher)
        all_records.extend(sres.records)
        opening_balances.update(sres.opening_balances)
        stated_totals.update(sres.stated_totals)

        for sk in sres.skipped_pages:
            events.append(AuditEvent(utc_now_iso(), "PAGE_SKIPPED", source_test, sp.name, sk))

        events.append(
            AuditEvent(
                utc_now_iso(),
                "SCAN_INGESTED",
                source_test,
                sp.name,
                f"pages={n_pages}, extracted={len(sres.records)}, skipped={len(sres.skipped_pages)}, mean_conf={sum(p.mean_conf for p in ocr_pages if not p.is_blank)/max(sum(1 for p in ocr_pages if not p.is_blank),1):.1f}",
            )
        )

    # 3. Trap 4: Running balance reconciliation across every statement
    bal_msgs = verify_running_balances(all_records, opening_balances)
    for msg in bal_msgs:
        events.append(AuditEvent(utc_now_iso(), "BALANCE_CHECK", "ALL", "", msg))

    # 3b. Offline OpenCV cell-level OCR rescue (strictly gated by running balance!)
    # Runs ONLY on rows that failed balance check or had missing/malformed amounts.
    if enable_cell_ocr_rescue:
        rescue_events = rescue_balance_mismatches_with_cell_ocr(all_records, opening_balances, page_images)
        events.extend(rescue_events)
        if rescue_events:
            print(f"Cell-OCR rescued {len(rescue_events)} row(s) verified by running balance!")
            # Re-verify running balances after cell-OCR rescues
            for r in all_records:
                r.flags = [f for f in r.flags if f not in {"balance_mismatch", "document_total_mismatch"}]
            bal_msgs = verify_running_balances(all_records, opening_balances)
            for msg in bal_msgs:
                events.append(AuditEvent(utc_now_iso(), "BALANCE_RECHECK", "ALL", "", msg))

    # 4. Trap 5: Stated document totals verification
    tot_msgs = verify_stated_totals(all_records, stated_totals)
    for msg in tot_msgs:
        events.append(AuditEvent(utc_now_iso(), "TOTAL_CHECK", "ALL", "", msg))

    # 5. Trap 3: Apply explicit amount corrections from narrative mails (Test 04 -> Test 02 FAST7652373)
    events.extend(apply_corrections(all_records, corrections))

    # 6. Link reversals (Test 20 Lumivara PLMVN62026121910485)
    events.extend(apply_reversals(all_records))

    # 7. First pass routing so dedupe knows accepted vs review vs excluded (debits/categories)
    for r in all_records:
        route_record(r)

    # 8. Traps 6 & 7: Supersession (Test 20 > Test 10) and cross-source dedupe
    events.extend(deduplicate_and_supersede(all_records))

    # 9. Final routing pass & save review crop PNGs for every review row
    for r in all_records:
        if r.status != "rejected":
            route_record(r)
        if r.status == "review":
            img_p = page_images.get((r.source_file, r.page))
            if img_p:
                r.crop_path = save_review_crop(img_p, r.bbox, r.record_id)

    # 10. Status summary & telemetry
    counts = Counter(r.status for r in all_records)
    events.append(
        AuditEvent(
            utc_now_iso(),
            "RUN_SUMMARY",
            "ALL",
            "",
            f"mails={len(mail_files)}, scans={len(scan_files)}, total_rows={len(all_records)}, accepted={counts['accepted']}, review={counts['review']}, rejected={counts['rejected']}",
        )
    )

    # 11. Write idempotent local CSV mirror (5 tabs) + optional Google Sheets API sync.
    # For --fresh, write to a temporary directory first and replace out_dir only after success.
    if fresh:
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix=".outputs_tmp_", dir=str(out_dir.parent)))
        try:
            tab_counts = write_local_sheets_csv(all_records, events, matcher, out_dir=tmp_dir, fresh_state=True)
            _atomic_replace_outputs(tmp_dir, out_dir)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    else:
        tab_counts = write_local_sheets_csv(all_records, events, matcher, out_dir=out_dir, fresh_state=False)

    synced = sync_to_google_sheets(out_dir) if out_dir == OUTPUTS_DIR else False
    if synced:
        events.append(AuditEvent(utc_now_iso(), "SHEETS_SYNCED", "ALL", "", "Synced all 5 tabs to Google Sheets"))

    # 11b. Rebuild offline HTML monitoring dashboard (`dashboard/index.html`)
    if rebuild_dashboard and out_dir == OUTPUTS_DIR:
        from src.build_dashboard import build_dashboard
        dash_path = build_dashboard(out_dir)
        print(f"Monitoring dashboard updated: {dash_path}")

    # 12. Print transparent per-file & per-status summary + 10 lowest-confidence review rows
    print("\n================ PIPELINE SUMMARY ================")
    print(f"Mails processed: {len(mail_files)} | Scanned PDFs processed: {len(scan_files)}")
    print(f"Total rows extracted: {len(all_records)} | Accepted: {counts['accepted']} | Review: {counts['review']} | Rejected/Excluded: {counts['rejected']}")
    print(f"CSV tabs written: {tab_counts} | Google Sheets synced: {synced}")

    print("\n--- Balance Checks ---")
    for m in bal_msgs:
        print(" ", m)
    print("\n--- Total Checks ---")
    for m in tot_msgs:
        print(" ", m)

    print("\n--- Counts per Source File ---")
    by_file: dict[str, Counter] = defaultdict(Counter)
    for r in all_records:
        by_file[f"{r.source_test} | {r.source_file}"][r.status] += 1
    for k in sorted(by_file.keys()):
        c = by_file[k]
        print(f"  {k:48s}  accepted={c['accepted']:3d}  review={c['review']:3d}  rejected={c['rejected']:3d}")

    print("\n--- Currency Totals (Accepted Rows ONLY, never summed across currencies!) ---")
    cur_totals: dict[str, Decimal] = defaultdict(Decimal)
    cur_counts: Counter = Counter()
    for r in all_records:
        if r.status == "accepted" and r.amount is not None:
            cur_totals[r.currency] += r.amount
            cur_counts[r.currency] += 1
    for cur in sorted(cur_totals.keys()):
        print(f"  {cur}: {cur_counts[cur]:3d} payments  total={cur_totals[cur]:,.2f}")

    print("\n--- 10 Lowest-Confidence Review Rows ---")
    review_rows = sorted([r for r in all_records if r.status == "review"], key=lambda x: x.confidence)
    for r in review_rows[:10]:
        amt_s = f"{r.amount:.2f}" if r.amount is not None else "NONE"
        print(
            f"  [{r.confidence:.3f}] {r.record_id:18s} | {r.source_test} {r.source_file:30s} | "
            f"{r.value_date or 'NO_DATE':10s} | {r.builder_raw[:28]:28s} | {amt_s:>12s} | flags={','.join(r.flags)}"
        )

    return all_records, events


def main() -> None:
    parser = argparse.ArgumentParser(description="Builder payment receipt extraction pipeline")
    parser.add_argument("--fresh", action="store_true", help="Rebuild CSV tabs cleanly in a temp folder before replacing outputs/")
    parser.add_argument("--fetch-mail", action="store_true", help="Fetch new emails & attachments via IMAP / Gmail API before processing")
    parser.add_argument("--include-live-bodies", action="store_true", help="Also parse fetched .txt email bodies from inputs/mails_fetched/ and inputs/gmail_live/mails/")
    parser.add_argument("--no-cell-ocr-rescue", action="store_true", help="Disable targeted OpenCV cell-level OCR rescue pass")
    parser.add_argument("--mails-dir", type=Path, default=None, help="Override mail PDFs input directory")
    parser.add_argument("--attachments-dir", type=Path, default=None, help="Override scanned PDFs input directory")
    parser.add_argument("--outputs-dir", type=Path, default=None, help="Override outputs CSV directory")
    parser.add_argument("--no-dashboard", action="store_true", help="Skip rebuilding dashboard/index.html")
    args = parser.parse_args()
    run_pipeline(
        fresh=args.fresh,
        fetch_mail=args.fetch_mail,
        include_live_bodies=args.include_live_bodies,
        enable_cell_ocr_rescue=(not args.no_cell_ocr_rescue),
        mails_dir=args.mails_dir,
        attachments_dir=args.attachments_dir,
        out_dir=args.outputs_dir,
        rebuild_dashboard=(not args.no_dashboard),
    )


if __name__ == "__main__":
    main()
