"""Unit tests for content-based mail layout detection and scan metadata auto-detection."""
from pathlib import Path

from src.extract_mail import detect_mail_layout
from src.extract_scan import detect_scan_metadata
from src.ocr import OCRPageResult


def _fake_page(text: str) -> OCRPageResult:
    return OCRPageResult(
        source_file="new_upload.pdf",
        page=1,
        image_path=Path("."),
        processed_image_path=Path("."),
        text=text,
        mean_conf=90.0,
        extraction_method="tesseract_psm6",
        rotation_applied=0,
        skew_angle=0.0,
        is_blank=False,
        is_unreadable=False,
    )


def test_detect_mail_layouts():
    assert detect_mail_layout("Hi, PFA.\nRegards,\nPrachi") == "cover_note"
    assert detect_mail_layout("Date|Narration|Ref|Withdrawal|Deposit\n08.12.2026|X|REF1||100.00") == "pipe_export"
    assert detect_mail_layout("Builder Date UTR Invoice Amount\nVaishora 10/12/2026 UTR1 INV 200 100.00\nSub total 100.00") == "grouped_subtotals"
    assert detect_mail_layout("Crescent Gulf Dubai (AED)\n02/12/2026 650,000.00 Inward Remittance REF CGB123\nCoral Bay Australia (AUD)") == "fx_multi_currency"
    assert detect_mail_layout("08 DEC 2026\nNEFT-FOO\nREF ABC123\nINR 4,00,610.00 CR\nBAL 85,15,244.20") == "portal_wrapped_bal"
    assert detect_mail_layout("Date Description Chq / Ref No Amount Dr / Cr\n01/12/2026 X 123 100.00 CR") == "table_drcr"
    assert detect_mail_layout("Date Particulars Ref Credit\n12/12/2026 IMPS-123-FOO 123 100.00") == "simple_credit_table"
    assert detect_mail_layout("Hi team, update for today, 7 Dec 2026. Sarovanta has paid Rs. 4.5 lakh today, UTR MERBN62026120773608.") == "narrative"
    assert detect_mail_layout("Value Date Chq / Ref Transaction Details Debit Credit Balance\n04-Dec-2026 OPENING BALANCE 18,40,250.00") == "balance_table_drcr_split"


def test_detect_scan_metadata_unseen_filenames():
    p_adv = _fake_page("KESTOVAR HOUSING FINANCE LTD  PAYMENT ADVICE\nWe have credited to your Stonecrest Bank account (Capital).\nNet amount paid 7,56,200.00")
    st, acct, dt = detect_scan_metadata([p_adv], "random_advice_99.pdf")
    assert dt == "payment_advice"
    assert acct == "Stonecrest Capital"
    assert st.startswith("AUTO_")

    p_chq = _fake_page("Cheque register, Stonecrest Interiors Dec 2026\nDate Received from Chq no Amount Bank")
    _, acct_c, dt_c = detect_scan_metadata([p_chq], "photo_jan.pdf")
    assert dt_c == "cheque_register"
    assert "Stonecrest" in acct_c

    p_comb = _fake_page("LOTUSFIELD BANK\nStatement type COMBINED STATEMENT, 2 ACCOUNTS\nACCOUNT 1 SAMPLE YARDS CAPITAL\nACCOUNT 2 SAMPLE YARDS INTERIORS")
    _, acct_cb, dt_cb = detect_scan_metadata([p_comb], "combo_jan.pdf")
    assert dt_cb == "bank_statement_combined"

    p_rev = _fake_page("SILVERMOOR BANK\nAccount name SAMPLE YARDS CAPITAL\nDate Narration Debit Credit Balance")
    _, acct_r, dt_r = detect_scan_metadata([p_rev], "Silvermoor_Jan_revised.pdf")
    assert dt_r == "bank_statement_revised"
    assert acct_r == "Silvermoor Capital"
