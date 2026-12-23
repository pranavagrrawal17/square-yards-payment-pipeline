"""Unit tests verifying --fresh safety: empty inputs never wipe outputs/, valid inputs write atomically."""
from pathlib import Path

import pytest

from src.config import ATTACHMENTS_DIR, MAILS_DIR
from src.pipeline import NO_INPUTS_MESSAGE, run_pipeline


def test_empty_inputs_exit_nonzero_and_leave_outputs_unchanged(tmp_path: Path, capsys):
    empty_mails = tmp_path / "mails"
    empty_atts = tmp_path / "attachments"
    empty_mails.mkdir()
    empty_atts.mkdir()
    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    sentinel = out_dir / "Payments.csv"
    sentinel.write_text("record_id\nkeep_me\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        run_pipeline(
            fresh=True,
            mails_dir=empty_mails,
            attachments_dir=empty_atts,
            out_dir=out_dir,
            rebuild_dashboard=False,
        )

    assert exc.value.code != 0
    captured = capsys.readouterr()
    assert NO_INPUTS_MESSAGE in captured.err
    assert sentinel.read_text(encoding="utf-8") == "record_id\nkeep_me\n"
    assert not list(tmp_path.glob(".outputs_tmp_*"))


def test_missing_attachment_folder_exits_nonzero_and_preserves_outputs(tmp_path: Path):
    mails = tmp_path / "mails"
    mails.mkdir()
    (mails / "dummy.pdf").write_bytes(b"%PDF-1.4")
    missing_atts = tmp_path / "does_not_exist"
    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    sentinel = out_dir / "Review.csv"
    sentinel.write_text("record_id\npreserved\n", encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        run_pipeline(
            fresh=True,
            mails_dir=mails,
            attachments_dir=missing_atts,
            out_dir=out_dir,
            rebuild_dashboard=False,
        )

    assert exc.value.code != 0
    assert sentinel.read_text(encoding="utf-8") == "record_id\npreserved\n"


def test_valid_inputs_write_outputs_atomically(tmp_path: Path):
    """Run against one real mail PDF + one real attachment PDF (skip if raw inputs absent)."""
    sample_mail = MAILS_DIR / "Test 1.pdf"
    sample_att = ATTACHMENTS_DIR / "Payment_advices_16_Dec.pdf"
    if not (sample_mail.exists() and sample_att.exists()):
        pytest.skip("Local raw PDF inputs not present")

    mails = tmp_path / "mails"
    atts = tmp_path / "attachments"
    out_dir = tmp_path / "outputs"
    mails.mkdir()
    atts.mkdir()
    (mails / sample_mail.name).write_bytes(sample_mail.read_bytes())
    (atts / sample_att.name).write_bytes(sample_att.read_bytes())

    run_pipeline(
        fresh=True,
        mails_dir=mails,
        attachments_dir=atts,
        out_dir=out_dir,
        rebuild_dashboard=False,
        enable_cell_ocr_rescue=False,
    )

    for tab in ("Payments.csv", "Review.csv", "Excluded.csv", "Log.csv", "Builder_Aliases.csv"):
        p = out_dir / tab
        assert p.exists(), f"Missing {tab}"
        assert p.stat().st_size > 0, f"Empty {tab}"
    assert not list(tmp_path.glob(".outputs_tmp_*"))
