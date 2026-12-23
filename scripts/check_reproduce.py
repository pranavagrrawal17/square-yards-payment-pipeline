"""Verify reproducibility by running the pipeline into a temp directory and comparing against outputs/.

Never modifies committed files in `outputs/`.

Usage:
    .venv/bin/python scripts/check_reproduce.py
"""
from __future__ import annotations

import csv
import shutil
import sys
import tempfile
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import ATTACHMENTS_DIR, MAILS_DIR, OUTPUTS_DIR
from src.pipeline import NO_INPUTS_MESSAGE, run_pipeline


def _read_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _currency_totals(rows: list[dict[str, str]]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        amt = (r.get("amount") or "").strip()
        cur = (r.get("currency") or "").strip().upper()
        if amt and cur:
            totals[cur] += Decimal(amt)
    return dict(sorted(totals.items()))


def main() -> int:
    mail_pdfs = sorted(MAILS_DIR.glob("*.pdf")) if MAILS_DIR.is_dir() else []
    att_pdfs = sorted(ATTACHMENTS_DIR.glob("*.pdf")) if ATTACHMENTS_DIR.is_dir() else []
    if not mail_pdfs or not att_pdfs:
        print(NO_INPUTS_MESSAGE, file=sys.stderr)
        return 1

    print(f"Inputs found: {len(mail_pdfs)} mail PDFs, {len(att_pdfs)} attachment PDFs")
    tmp_dir = Path(tempfile.mkdtemp(prefix="reproduce_check_"))
    all_ok = True
    try:
        run_pipeline(
            fresh=True,
            mails_dir=MAILS_DIR,
            attachments_dir=ATTACHMENTS_DIR,
            out_dir=tmp_dir,
            rebuild_dashboard=False,
        )

        print("\n================ REPRODUCIBILITY CHECK ================")
        for fn in ("Payments.csv", "Review.csv", "Excluded.csv"):
            exp_rows = _read_rows(OUTPUTS_DIR / fn)
            got_rows = _read_rows(tmp_dir / fn)
            ok_cnt = len(exp_rows) == len(got_rows)
            status = "PASS" if ok_cnt else "FAIL"
            print(f"  [{status}] {fn} row count: got={len(got_rows)} expected={len(exp_rows)}")
            if not ok_cnt:
                all_ok = False

            if fn == "Payments.csv":
                exp_tot = _currency_totals(exp_rows)
                got_tot = _currency_totals(got_rows)
                for cur in sorted(set(exp_tot) | set(got_tot)):
                    ev = exp_tot.get(cur, Decimal("0.00"))
                    gv = got_tot.get(cur, Decimal("0.00"))
                    ok_cur = ev == gv
                    st_cur = "PASS" if ok_cur else "FAIL"
                    print(f"  [{st_cur}] {fn} {cur} total: got={gv:,.2f} expected={ev:,.2f}")
                    if not ok_cur:
                        all_ok = False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    print("=======================================================")
    print("OVERALL:", "PASS" if all_ok else "FAIL")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
