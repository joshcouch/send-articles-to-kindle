"""Unit tests for recency filtering, persistent output library, sent-only logging, and --include."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import main as cli
from mailer import MailerConfig
from models import Article, Document, is_document_recent, parse_document_date
from sources.paul_graham import PaulGrahamSource
from sources.works_in_progress import WorksInProgressSource
from state import StateStore


def test_parse_document_date_and_recency() -> None:
    assert parse_document_date("12th October 2026") == dt.date(2026, 10, 12)
    assert parse_document_date("September 2026") == dt.date(2026, 9, 30)
    assert parse_document_date("March 2008, rev. June 2010") == dt.date(2008, 3, 31)
    assert parse_document_date("") is None

    cutoff = dt.date(2026, 9, 25)
    assert is_document_recent("12th October 2026", cutoff) is True
    assert is_document_recent("September 2026", cutoff) is True
    assert is_document_recent("July 2023", cutoff) is False
    assert is_document_recent("", cutoff) is True
    assert is_document_recent("July 2023", None) is True


def test_state_store_migrates_legacy_format_and_tracks_library(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"paul_graham": ["https://paulgraham.com/old.html"]}), encoding="utf-8")

    store = StateStore(state_file)
    assert store.get_seen("paul_graham") == {"https://paulgraham.com/old.html"}

    store.record_library_item(
        source="paul_graham",
        doc_id="https://paulgraham.com/new.html",
        title="Paul Graham - New Essay",
        date="October 2026",
        epub_path=tmp_path / "Paul Graham - New Essay.epub",
        sent_to_kindle=True,
        status="sent",
    )

    reloaded = StateStore(state_file)
    assert reloaded.get_seen("paul_graham") == {
        "https://paulgraham.com/old.html",
        "https://paulgraham.com/new.html",
    }
    entry = reloaded.get_library_entry("https://paulgraham.com/new.html")
    assert entry is not None
    assert entry["sent_to_kindle"] is True
    assert entry["status"] == "sent"
    assert entry["sent_at"] is not None


def test_source_search_matching() -> None:
    pg_index = [
        ("https://paulgraham.com/powerful.html", "Making Startups Powerful"),
        ("https://paulgraham.com/greatwork.html", "How to Do Great Work"),
    ]
    assert PaulGrahamSource.match_index(pg_index, "greatwork")[0][0] == "https://paulgraham.com/greatwork.html"
    assert PaulGrahamSource.match_index(pg_index, "How to Do Great Work")[0][0] == "https://paulgraham.com/greatwork.html"
    assert PaulGrahamSource.match_index(pg_index, "startups")[0][0] == "https://paulgraham.com/powerful.html"

    wip_catalog = [
        ("https://worksinprogress.co/issue-25/", "Issue 25"),
        ("https://worksinprogress.co/issue/chinas-growth-machine/", "China’s growth machines"),
        ("https://worksinprogress.co/issue/why-we-stopped-building-cut-and-cover/", "Why we stopped building cut and cover"),
    ]
    assert WorksInProgressSource.match_catalog(wip_catalog, "China's growth machines")[0][0] == "https://worksinprogress.co/issue/chinas-growth-machine/"
    assert WorksInProgressSource.match_catalog(wip_catalog, "cut and cover")[0][0] == "https://worksinprogress.co/issue/why-we-stopped-building-cut-and-cover/"
    assert WorksInProgressSource.match_catalog(wip_catalog, "issue-25")[0][0] == "https://worksinprogress.co/issue-25/"


def test_cli_grows_output_library_and_logs_only_emailed_articles(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recent_doc = Document(
        id="https://paulgraham.com/recent.html",
        title="Paul Graham - Recent Essay",
        author="Paul Graham",
        date="November 2026",
        source="paul_graham",
        url="https://paulgraham.com/recent.html",
        articles=[Article(title="Recent Essay", author="Paul Graham", html_content="<p>Fresh.</p>")],
    )
    old_doc = Document(
        id="https://paulgraham.com/old.html",
        title="Paul Graham - Old Essay",
        author="Paul Graham",
        date="July 2023",
        source="paul_graham",
        url="https://paulgraham.com/old.html",
        articles=[Article(title="Old Essay", author="Paul Graham", html_content="<p>Classic.</p>")],
    )

    class FakeSource:
        name = "paul_graham"

        def __enter__(self) -> FakeSource:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def fetch_new(self, seen_ids: set[str], limit: int | None = None) -> list[Document]:
            return [recent_doc, old_doc]

    fake_cfg = MailerConfig("smtp.test", 587, "u@test", "pw", "k@kindle.com", "u@test")
    sent_files: list[str] = []

    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    with (
        patch.dict(cli.SOURCES, {"paul_graham": FakeSource}),
        patch.object(cli.MailerConfig, "from_env", return_value=fake_cfg),
        patch.object(cli, "send_epub", side_effect=lambda path, **kw: sent_files.append(Path(path).name)),
    ):
        rc = cli.main(
            [
                "--source",
                "paul_graham",
                "--since",
                "2026-09-01",
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 0
    # Both EPUBs persist in output/ so the local library grows
    assert (out_dir / "Paul Graham - Recent Essay.epub").exists()
    assert (out_dir / "Paul Graham - Old Essay.epub").exists()
    # Only the recent essay was emailed to Kindle
    assert sent_files == ["Paul Graham - Recent Essay.epub"]

    # library.log ONLY contains successfully emailed articles
    log_text = (out_dir / "library.log").read_text(encoding="utf-8")
    assert "SENT | Paul Graham - Recent Essay" in log_text
    assert "Old Essay" not in log_text

    # state.json ONLY records successfully emailed articles
    store = StateStore(state_file)
    assert store.get_seen("paul_graham") == {recent_doc.id}
    assert store.get_library_entry(recent_doc.id)["sent_to_kindle"] is True
    assert store.get_library_entry(old_doc.id) is None

    # Console summary shows both SENT and SAVED ONLY clearly
    captured = capsys.readouterr().out
    assert "=== Run Summary ===" in captured
    assert "[SENT] Paul Graham - Recent Essay" in captured
    assert "[SAVED ONLY] Paul Graham - Old Essay" in captured


def test_cli_failed_email_is_not_logged_to_library_log_or_state(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    doc = Document(
        id="https://paulgraham.com/recent.html",
        title="Paul Graham - Recent Essay",
        author="Paul Graham",
        date="November 2026",
        source="paul_graham",
        url="https://paulgraham.com/recent.html",
        articles=[Article(title="Recent Essay", author="Paul Graham", html_content="<p>Fresh.</p>")],
    )

    class FakeSource:
        name = "paul_graham"

        def __enter__(self) -> FakeSource:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def fetch_new(self, seen_ids: set[str], limit: int | None = None) -> list[Document]:
            return [doc]

    fake_cfg = MailerConfig("smtp.test", 587, "u@test", "pw", "k@kindle.com", "u@test")
    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    with (
        patch.dict(cli.SOURCES, {"paul_graham": FakeSource}),
        patch.object(cli.MailerConfig, "from_env", return_value=fake_cfg),
        patch.object(cli, "send_epub", side_effect=RuntimeError("SMTP auth failed")),
    ):
        rc = cli.main(
            [
                "--source",
                "paul_graham",
                "--since",
                "2026-09-01",
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 1
    # EPUB was built, but email failed -> NOT logged in library.log or state.json
    assert not (out_dir / "library.log").exists()
    assert not state_file.exists()

    # Console clearly shows the failure
    captured = capsys.readouterr().out
    assert "[FAILED] Paul Graham - Recent Essay" in captured
    assert "SMTP auth failed" in captured


def test_cli_include_and_include_file_bypass_recency_cutoff(tmp_path: Path) -> None:
    classic_doc = Document(
        id="https://paulgraham.com/greatwork.html",
        title="Paul Graham - How to Do Great Work",
        author="Paul Graham",
        date="July 2023",
        source="paul_graham",
        url="https://paulgraham.com/greatwork.html",
        articles=[Article(title="How to Do Great Work", author="Paul Graham", html_content="<p>Work.</p>")],
    )

    include_file = tmp_path / "reading_list.txt"
    include_file.write_text("# My classics\nHow to Do Great Work\n", encoding="utf-8")

    fake_cfg = MailerConfig("smtp.test", 587, "u@test", "pw", "k@kindle.com", "u@test")
    sent_files: list[str] = []
    out_dir = tmp_path / "output"
    state_file = tmp_path / "state.json"

    with (
        patch.object(cli.MailerConfig, "from_env", return_value=fake_cfg),
        patch.object(cli, "resolve_include", return_value=classic_doc) as mock_resolve,
        patch.object(cli, "send_epub", side_effect=lambda path, **kw: sent_files.append(Path(path).name)),
    ):
        rc = cli.main(
            [
                "--include-file",
                str(include_file),
                "--since",
                "2026-10-01",
                "--output-dir",
                str(out_dir),
                "--state-file",
                str(state_file),
            ]
        )

    assert rc == 0
    mock_resolve.assert_called_once_with("How to Do Great Work", source_names=list(cli.SOURCES.keys()))
    assert (out_dir / "Paul Graham - How to Do Great Work.epub").exists()
    assert sent_files == ["Paul Graham - How to Do Great Work.epub"]
    assert "SENT | Paul Graham - How to Do Great Work" in (out_dir / "library.log").read_text(encoding="utf-8")
