"""Unit tests for state persistence and SMTP email construction."""

from __future__ import annotations

from pathlib import Path

import pytest

from mailer import KINDLE_MAX_FILE_BYTES, MailerConfig, build_epub_email
from state import StateStore


def test_state_store_roundtrip_and_dedup(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    store = StateStore(state_file)
    assert store.get_seen("paul_graham") == set()

    assert store.mark_seen("paul_graham", "https://paulgraham.com/a.html") is True
    assert store.mark_seen("paul_graham", "https://paulgraham.com/a.html") is False

    added = store.mark_many_seen(
        "paul_graham",
        ["https://paulgraham.com/a.html", "https://paulgraham.com/b.html"],
    )
    assert added == 1

    reloaded = StateStore(state_file)
    assert reloaded.get_seen("paul_graham") == {
        "https://paulgraham.com/a.html",
        "https://paulgraham.com/b.html",
    }


def test_build_epub_email_attaches_epub_and_enforces_size_limit(tmp_path: Path) -> None:
    cfg = MailerConfig(
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_user="sender@example.com",
        smtp_pass="secret",
        kindle_email="reader@kindle.com",
        from_email="sender@example.com",
    )

    epub_file = tmp_path / "Paul Graham - Test.epub"
    epub_file.write_bytes(b"PK\x03\x04fake-epub-content")

    msg = build_epub_email(epub_file, cfg)
    assert msg["To"] == "reader@kindle.com"
    assert msg["From"] == "sender@example.com"
    assert msg["Subject"] == "Paul Graham - Test"

    attachments = list(msg.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_content_type() == "application/epub+zip"
    assert attachments[0].get_filename() == "Paul Graham - Test.epub"
    assert attachments[0].get_payload(decode=True) == b"PK\x03\x04fake-epub-content"

    # Oversized file check
    huge_file = tmp_path / "huge.epub"
    with huge_file.open("wb") as fh:
        fh.seek(KINDLE_MAX_FILE_BYTES + 1)
        fh.write(b"\x00")
    with pytest.raises(ValueError, match="50 MB"):
        build_epub_email(huge_file, cfg)
