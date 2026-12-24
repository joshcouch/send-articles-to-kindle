"""CLI entrypoint for the Kindle Article & Issue Scraper."""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

# Silence noisy optional-dependency warning emitted when trafilatura imports urllib3
warnings.filterwarnings("ignore", message=".*SOCKS support.*")

from dotenv import load_dotenv

from epub_builder import build_epub
from images import DEFAULT_MAX_WIDTH, ImageProcessor
from mailer import MailerConfig, send_epub
from models import Document, is_document_recent
from sources import SOURCES, fetch_by_url, resolve_include
from state import DEFAULT_STATE_PATH, StateStore

logger = logging.getLogger("kindle_articles")

DEFAULT_OUTPUT_DIR = Path("output")
DEFAULT_MAX_AGE_DAYS = 90


@dataclass
class RunResult:
    """Summary entry for a single processed document shown in the console report."""

    title: str
    status: str  # "SENT", "SAVED ONLY", "DRY-RUN (would send)", "DRY-RUN (would skip)", "FAILED"
    detail: str
    epub_path: Path | None = None


def _default_max_age_days() -> int:
    load_dotenv()
    raw = os.getenv("MAX_AGE_DAYS", str(DEFAULT_MAX_AGE_DAYS)).strip()
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MAX_AGE_DAYS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kindle-articles",
        description=(
            "Scrape web articles and issues, grow a local EPUB library in output/, "
            "and email recent (or explicitly included) items to Kindle."
        ),
    )
    parser.add_argument(
        "--source",
        choices=sorted(SOURCES.keys()),
        help="Run only a single named source (also scopes --include title lookups).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and save .epub files to output/ without emailing or updating state.json / library.log.",
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Populate state.json with all existing items from configured sources without scraping or emailing.",
    )
    parser.add_argument(
        "--url",
        action="append",
        default=[],
        help="Scrape and include a specific issue or essay URL (repeatable; bypasses recency cutoff).",
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="QUERY",
        help=(
            "Include a specific article or issue by URL, slug, or title "
            "(e.g. 'How to Do Great Work', 'greatwork', 'issue-25'). Repeatable; bypasses recency cutoff."
        ),
    )
    parser.add_argument(
        "--include-file",
        type=Path,
        default=None,
        help="Path to a text file with one URL, slug, or title per line (# comments ignored).",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=None,
        help=(
            f"Only email items published within the last N days; older items are saved to output/ only "
            f"(default: {DEFAULT_MAX_AGE_DAYS}, or MAX_AGE_DAYS env var; use 0 to disable)."
        ),
    )
    parser.add_argument(
        "--since",
        type=str,
        default=None,
        metavar="YYYY-MM-DD",
        help="Only email items published on or after this date (overrides --max-age-days).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of new documents to fetch per source (useful for testing).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Local EPUB library directory (default: output/).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=DEFAULT_STATE_PATH,
        help="Path to state JSON file (default: state.json).",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Path to sent-articles log file (default: <output-dir>/library.log).",
    )
    parser.add_argument(
        "--max-image-width",
        type=int,
        default=DEFAULT_MAX_WIDTH,
        help=f"Maximum width in pixels for embedded EPUB images (default: {DEFAULT_MAX_WIDTH}).",
    )
    parser.add_argument(
        "--color",
        action="store_true",
        help="Keep full color in embedded images instead of converting to grayscale.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    return parser


def _resolve_cutoff_date(
    since: str | None,
    max_age_days: int | None,
    today: dt.date | None = None,
) -> dt.date | None:
    if since:
        try:
            return dt.date.fromisoformat(since.strip())
        except ValueError as exc:
            raise ValueError(f"--since must be YYYY-MM-DD, got: {since!r}") from exc

    days = _default_max_age_days() if max_age_days is None else max_age_days
    if days <= 0:
        return None
    ref = today or dt.date.today()
    return ref - dt.timedelta(days=days)


def _load_include_file(path: Path) -> list[str]:
    if not path.exists():
        raise FileNotFoundError(f"Include file not found: {path}")
    queries: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            queries.append(stripped)
    return queries


def _configure_console_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)

    stream_handlers = [
        h for h in root.handlers
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
    ]
    if not stream_handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        handler.setFormatter(fmt)
        root.addHandler(handler)
    else:
        for handler in stream_handlers:
            handler.setLevel(level)
            handler.setFormatter(fmt)

    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)


def append_sent_log(
    log_file: Path,
    doc: Document,
    epub_path: Path,
    kindle_email: str,
) -> None:
    """Append a line to library.log ONLY after an article has been successfully emailed."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    size_mb = epub_path.stat().st_size / (1024 * 1024)
    date_label = doc.date or "undated"
    line = (
        f"{timestamp} | SENT | {doc.title} | date={date_label} | "
        f"file={epub_path} ({size_mb:.2f} MB) | to={kindle_email}\n"
    )
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(line)


def _print_console_summary(results: list[RunResult], errors: int) -> None:
    print("\n=== Run Summary ===")
    if not results:
        print("No new articles or issues to process.")
    else:
        for r in results:
            print(f"  [{r.status}] {r.title} — {r.detail}")
    sent_count = sum(1 for r in results if r.status == "SENT")
    saved_only = sum(1 for r in results if r.status == "SAVED ONLY")
    dry_runs = sum(1 for r in results if r.status.startswith("DRY-RUN"))
    failed = sum(1 for r in results if r.status == "FAILED")
    print(
        f"Totals: sent={sent_count}, saved_only={saved_only}, "
        f"dry_run={dry_runs}, failed={failed or errors}"
    )


def _process_document(
    doc: Document,
    *,
    dry_run: bool,
    output_dir: Path,
    log_file: Path,
    state: StateStore | None,
    mailer_config: MailerConfig | None,
    image_processor: ImageProcessor,
    cutoff_date: dt.date | None,
    force_send: bool = False,
) -> RunResult:
    """Build EPUB into output_dir (growing the library) and email if eligible.

    Articles are only logged to library.log and recorded in state.json AFTER
    successful email delivery.
    """
    epub_path = build_epub(doc, output_dir=output_dir, image_processor=image_processor)
    size_mb = epub_path.stat().st_size / (1024 * 1024)
    date_label = doc.date or "undated"

    should_send = force_send or is_document_recent(doc.date, cutoff_date)

    if dry_run:
        if should_send:
            detail = f"{epub_path} ({size_mb:.2f} MB, {date_label}) — would email to Kindle"
            logger.info("[DRY-RUN] %s — %s", doc.title, detail)
            return RunResult(title=doc.title, status="DRY-RUN (would send)", detail=detail, epub_path=epub_path)
        detail = f"{epub_path} ({size_mb:.2f} MB, {date_label}) — older than {cutoff_date}, would save only"
        logger.info("[DRY-RUN] %s — %s", doc.title, detail)
        return RunResult(title=doc.title, status="DRY-RUN (would skip)", detail=detail, epub_path=epub_path)

    if not should_send:
        detail = (
            f"saved to {epub_path} ({size_mb:.2f} MB); "
            f"not emailed (published {date_label} < cutoff {cutoff_date})"
        )
        logger.info("[SAVED ONLY] %s — %s", doc.title, detail)
        return RunResult(title=doc.title, status="SAVED ONLY", detail=detail, epub_path=epub_path)

    assert mailer_config is not None
    send_epub(epub_path, config=mailer_config, subject=doc.title)

    # Only log to library.log and state.json AFTER send_epub succeeds
    append_sent_log(log_file, doc, epub_path, mailer_config.kindle_email)
    if state is not None:
        state.record_library_item(
            source=doc.source,
            doc_id=doc.id,
            title=doc.title,
            date=doc.date,
            epub_path=epub_path,
            sent_to_kindle=True,
            status="sent",
            mark_as_seen=bool(doc.source),
        )

    detail = f"emailed to {mailer_config.kindle_email} ({epub_path}, {size_mb:.2f} MB)"
    logger.info("[SENT] %s — %s", doc.title, detail)
    return RunResult(title=doc.title, status="SENT", detail=detail, epub_path=epub_path)


def run_seed(source_names: list[str], state: StateStore) -> int:
    """Populate state.json with all currently existing IDs without scraping content."""
    errors = 0
    for name in source_names:
        source_cls = SOURCES[name]
        try:
            with source_cls() as source:
                ids = source.list_all_ids()
            added = state.mark_many_seen(name, ids)
            logger.info(
                "[SEEDED] %s: %d total item(s) found, %d newly marked seen.",
                name,
                len(ids),
                added,
            )
        except Exception as exc:
            logger.error("Failed to seed source '%s': %s", name, exc)
            errors += 1
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_console_logging(args.verbose)

    log_file = args.log_file or (args.output_dir / "library.log")

    explicit_urls = list(args.url or [])
    explicit_includes = list(args.include or [])
    if args.include_file is not None:
        try:
            explicit_includes.extend(_load_include_file(args.include_file))
        except OSError as exc:
            logger.error("%s", exc)
            return 1

    has_explicit = bool(explicit_urls or explicit_includes)
    if args.seed and has_explicit:
        parser.error("--seed cannot be combined with --url, --include, or --include-file.")

    try:
        cutoff_date = _resolve_cutoff_date(args.since, args.max_age_days)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    state = StateStore(args.state_file)
    selected_sources = [args.source] if args.source else list(SOURCES.keys())

    if args.seed:
        return run_seed(selected_sources, state)

    mailer_config: MailerConfig | None = None
    if not args.dry_run:
        try:
            mailer_config = MailerConfig.from_env()
        except ValueError as exc:
            logger.error("%s", exc)
            return 1

    if cutoff_date is not None and not has_explicit:
        logger.info(
            "Recency filter: emailing items published on/after %s (older items saved to %s only).",
            cutoff_date,
            args.output_dir,
        )

    errors = 0
    results: list[RunResult] = []

    with ImageProcessor(
        max_width=args.max_image_width,
        grayscale=not args.color,
    ) as image_processor:
        if has_explicit:
            for url in explicit_urls:
                try:
                    doc = fetch_by_url(url)
                    results.append(
                        _process_document(
                            doc=doc,
                            dry_run=args.dry_run,
                            output_dir=args.output_dir,
                            log_file=log_file,
                            state=None if args.dry_run else state,
                            mailer_config=mailer_config,
                            image_processor=image_processor,
                            cutoff_date=cutoff_date,
                            force_send=True,
                        )
                    )
                except Exception as exc:
                    logger.error("[FAILED] %s — %s", url, exc)
                    results.append(RunResult(title=url, status="FAILED", detail=str(exc)))
                    errors += 1

            for query in explicit_includes:
                try:
                    doc = resolve_include(query, source_names=selected_sources)
                    results.append(
                        _process_document(
                            doc=doc,
                            dry_run=args.dry_run,
                            output_dir=args.output_dir,
                            log_file=log_file,
                            state=None if args.dry_run else state,
                            mailer_config=mailer_config,
                            image_processor=image_processor,
                            cutoff_date=cutoff_date,
                            force_send=True,
                        )
                    )
                except Exception as exc:
                    logger.error("[FAILED] %r — %s", query, exc)
                    results.append(RunResult(title=query, status="FAILED", detail=str(exc)))
                    errors += 1
        else:
            for name in selected_sources:
                source_cls = SOURCES[name]
                seen_ids = state.get_seen(name)
                logger.info("Checking source '%s' (%d seen item(s))...", name, len(seen_ids))
                try:
                    with source_cls() as source:
                        docs = source.fetch_new(seen_ids, limit=args.limit)
                except Exception as exc:
                    logger.error("Error fetching from source '%s': %s", name, exc)
                    errors += 1
                    continue

                if not docs:
                    logger.info("Source '%s': up to date (no new articles).", name)
                    continue

                logger.info("Source '%s': found %d new item(s).", name, len(docs))
                for doc in docs:
                    try:
                        results.append(
                            _process_document(
                                doc=doc,
                                dry_run=args.dry_run,
                                output_dir=args.output_dir,
                                log_file=log_file,
                                state=None if args.dry_run else state,
                                mailer_config=mailer_config,
                                image_processor=image_processor,
                                cutoff_date=cutoff_date,
                                force_send=False,
                            )
                        )
                    except Exception as exc:
                        logger.error("[FAILED] %s — %s", doc.title, exc)
                        results.append(RunResult(title=doc.title, status="FAILED", detail=str(exc)))
                        errors += 1

    _print_console_summary(results, errors)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
