"""Unit tests for send.py direct URL scraping and Kindle delivery."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

import main as cli
import send
from mailer import MailerConfig
from models import Article, Document
from sources import fetch_generic_url
from state import StateStore


def _make_doc(url: str, title: str, source: str = "custom") -> Document:
    return Document(
        id=url,
        title=title,
        author="Test Author",
        date="2026-12-20",
        source=source,
        url=url,
        articles=[Article(title=title, author="Test Author", html_content="<p>Hello Kindle.</p>", url=url)],
    )


def test_collect_urls_deduplicates_and_parses_file(tmp_path: Path) -> None:
    url_file = tmp_path / "urls.txt"
    url_file.write_text(
        "# Articles to send\n\nhttps://example.com/a\nhttps://example.com/b\n",
        encoding="utf-8",
    )
    urls = send.collect_urls(
        ["https://example.com/b", "https://example.com/c"],
        url_file=url_file,
    )
    assert urls == [
        "https://example.com/b",
        "https://example.com/c",
        "https://example.com/a",
    ]


def test_send_py_sends_multiple_urls_and_logs_only_emailed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url1 = "https://example.com/one"
    url2 = "https://paulgraham.com/greatwork.html"
    docs = {
        url1: _make_doc(url1, "Article One", source="custom"),
        url2: _make_doc(url2, "Paul Graham - How to Do Great Work", source="paul_graham"),
    }

    fake_cfg = MailerConfig("smtp.test", 587, "u@test", "pw", "k@kindle.com", "u@test")
    sent_files: list[str] = []
    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    with (
        patch.object(send.MailerConfig, "from_env", return_value=fake_cfg),
        patch.object(send, "fetch_by_url", side_effect=lambda u: docs[u]),
        patch.object(cli, "send_epub", side_effect=lambda path, **kw: sent_files.append(Path(path).name)),
    ):
        rc = send.main(
            [
                url1,
                url2,
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 0
    assert sent_files == ["Article One.epub", "Paul Graham - How to Do Great Work.epub"]
    assert (out_dir / "Article One.epub").exists()
    assert (out_dir / "Paul Graham - How to Do Great Work.epub").exists()

    log_text = (out_dir / "library.log").read_text(encoding="utf-8")
    assert "SENT | Article One" in log_text
    assert "SENT | Paul Graham - How to Do Great Work" in log_text

    store = StateStore(state_file)
    assert store.get_library_entry(url1)["sent_to_kindle"] is True
    assert store.get_library_entry(url2)["sent_to_kindle"] is True

    out = capsys.readouterr().out
    assert "[SENT] Article One" in out
    assert "[SENT] Paul Graham - How to Do Great Work" in out
    assert "Totals: sent=2, saved_only=0, dry_run=0, failed=0" in out


def test_send_py_handles_partial_failure_without_logging_failed_url(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    good_url = "https://example.com/good"
    bad_url = "not-a-url"
    fail_url = "https://example.com/fail-smtp"
    docs = {
        good_url: _make_doc(good_url, "Good Article"),
        fail_url: _make_doc(fail_url, "Fail SMTP Article"),
    }

    fake_cfg = MailerConfig("smtp.test", 587, "u@test", "pw", "k@kindle.com", "u@test")
    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    def fake_send_epub(path: Path, **kw: object) -> None:
        if "Fail SMTP" in Path(path).name:
            raise RuntimeError("SMTP rejected")

    with (
        patch.object(send.MailerConfig, "from_env", return_value=fake_cfg),
        patch.object(send, "fetch_by_url", side_effect=lambda u: docs[u]),
        patch.object(cli, "send_epub", side_effect=fake_send_epub),
    ):
        rc = send.main(
            [
                bad_url,
                fail_url,
                good_url,
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 1
    log_text = (out_dir / "library.log").read_text(encoding="utf-8")
    assert "Good Article" in log_text
    assert "Fail SMTP Article" not in log_text
    assert bad_url not in log_text

    store = StateStore(state_file)
    assert store.get_library_entry(good_url)["sent_to_kindle"] is True
    assert store.get_library_entry(fail_url) is None

    out = capsys.readouterr().out
    assert "[FAILED] not-a-url" in out
    assert "[FAILED] https://example.com/fail-smtp" in out
    assert "[SENT] Good Article" in out


def test_send_py_dry_run_from_file_skips_email_and_logs(tmp_path: Path) -> None:
    url = "https://example.com/essay"
    url_file = tmp_path / "list.txt"
    url_file.write_text(f"{url}\n", encoding="utf-8")
    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    with patch.object(send, "fetch_by_url", return_value=_make_doc(url, "Dry Run Essay")):
        rc = send.main(
            [
                "-f",
                str(url_file),
                "--dry-run",
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 0
    assert (out_dir / "Dry Run Essay.epub").exists()
    assert not (out_dir / "library.log").exists()
    assert not state_file.exists()


def test_fetch_generic_url_raises_on_unextractable_page() -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, text="<html><body></body></html>")
    )
    with httpx.Client(transport=transport) as client:
        with pytest.raises(ValueError, match="Could not extract readable article content"):
            fetch_generic_url("https://example.com/empty", client=client)
