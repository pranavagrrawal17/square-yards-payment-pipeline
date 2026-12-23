"""Offline unit tests for the read-only email connector (MIME parsing, attachments, inline images, idempotency)."""
from email.message import EmailMessage
from pathlib import Path

from src.mail_connector import _load_processed_ids, _save_processed_ids, save_mime_message


def test_save_mime_message_extracts_body_pdf_and_inline_image(tmp_path: Path):
    msg = EmailMessage()
    msg["Message-ID"] = "<abc123@example.com>"
    msg["Subject"] = "[TEST 09] Meridian Capital statement"
    msg["From"] = "ops@example.com"
    msg["Date"] = "Wed, 23 Dec 2026 15:59:00 +0530"
    msg.set_content("Hi,\nPFA the statement.\nRegards,\nPrachi")
    msg.add_attachment(
        b"%PDF-1.4 fake pdf bytes",
        maintype="application",
        subtype="pdf",
        filename="Meridian_Capital_11-12-2026.pdf",
    )
    msg.add_attachment(
        b"\x89PNG\r\n\x1a\n" + b"0" * 12000,
        maintype="image",
        subtype="png",
        filename="statement_screenshot.png",
    )

    out_mail = tmp_path / "mails"
    out_att = tmp_path / "attachments"
    res = save_mime_message(msg, out_mail_dir=out_mail, out_attach_dir=out_att)

    assert res.message_id == "<abc123@example.com>"
    assert res.body_text_path.exists()
    assert "PFA the statement." in res.body_text_path.read_text(encoding="utf-8")
    assert len(res.attachment_paths) == 1
    assert res.attachment_paths[0].name == "Meridian_Capital_11-12-2026.pdf"
    assert res.attachment_paths[0].exists()
    assert len(res.inline_image_paths) == 1
    assert res.inline_image_paths[0].exists()


def test_html_only_email_converted_cleanly(tmp_path: Path):
    msg = EmailMessage()
    msg["Message-ID"] = "<html456@example.com>"
    msg["Subject"] = "[TEST 04] Payment update"
    msg.add_alternative(
        "<html><body><p>Sarovanta paid 4.5 lakh today.</p><table><tr><td>A</td><td>100</td></tr></table></body></html>",
        subtype="html",
    )
    res = save_mime_message(msg, out_mail_dir=tmp_path / "m", out_attach_dir=tmp_path / "a")
    txt = res.body_text_path.read_text(encoding="utf-8")
    assert "Sarovanta paid 4.5 lakh today." in txt
    assert "A" in txt and "100" in txt


def test_processed_id_state_roundtrip(tmp_path: Path):
    state = tmp_path / "processed_messages.json"
    _save_processed_ids({"id_1", "id_2"}, state)
    loaded = _load_processed_ids(state)
    assert loaded == {"id_1", "id_2"}
