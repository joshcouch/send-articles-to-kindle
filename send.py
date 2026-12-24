"""CLI script to scrape a list of article/issue URLs directly and send them to Kindle."""

from __future__ import annotations

import argparse
import logging
import sys
import warnings
from pathlib import Path

# Silence noisy optional-dependency warning emitted when trafilatura imports urllib3
warnings.filterwarnings("ignore", message=".*SOCKS support.*")

from dotenv import load_dotenv

from images import DEFAULT_MAX_WIDTH, ImageProcessor
from mailer import MailerConfig
from main import (
    DEFAULT_OUTPUT_DIR,
    RunResult,
    _configure_console_logging,
    _print_console_summary,
    _process_document,
)
from sources import fetch_by_url
from state import DEFAULT_STATE_PATH, StateStore

logger = logging.getLogger("kindle_articles.send")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="send.py",
        description="Scrape one or more article/issue URLs directly, save EPUBs to output/, and email them to Kindle.",
    )
    parser.add_argument(
        "urls",
        nargs="*",
        help="One or more article or issue URLs to scrape and send.",
    )
    parser.add_argument(
        "-f",
        "--file",
        type=Path,
        default=None,
        metavar="PATH",
        help="Optional text file containing one URL per line (blank lines and # comments ignored).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and save .epub files to output/ without emailing or updating state.json / library.log.",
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


def _parse_url_lines(text: str) -> list[str]:
    urls: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            urls.append(stripped)
    return urls


def collect_urls(
    positional: list[str],
    url_file: Path | None = None,
    stdin_text: str | None = None,
) -> list[str]:
    """Combine URLs from positional args, optional file, and optional stdin, deduplicating in order."""
    raw: list[str] = [u.strip() for u in positional if u.strip()]

    if url_file is not None:
        if not url_file.exists():
            raise FileNotFoundError(f"URL file not found: {url_file}")
        raw.extend(_parse_url_lines(url_file.read_text(encoding="utf-8")))

    if stdin_text is not None:
        raw.extend(_parse_url_lines(stdin_text))

    seen: set[str] = set()
    deduped: list[str] = []
    for url in raw:
        if url not in seen:
            seen.add(url)
            deduped.append(url)
    return deduped


def send_urls(
    urls: list[str],
    *,
    dry_run: bool = False,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    state_file: Path = DEFAULT_STATE_PATH,
    log_file: Path | None = None,
    max_image_width: int = DEFAULT_MAX_WIDTH,
    grayscale: bool = True,
) -> tuple[list[RunResult], int]:
    """Fetch each URL, build its EPUB into output_dir, and email it to Kindle."""
    resolved_log = log_file or (output_dir / "library.log")
    state = StateStore(state_file)

    mailer_config: MailerConfig | None = None
    if not dry_run:
        mailer_config = MailerConfig.from_env()

    results: list[RunResult] = []
    errors = 0

    with ImageProcessor(max_width=max_image_width, grayscale=grayscale) as image_processor:
        for idx, url in enumerate(urls, start=1):
            logger.info("[%d/%d] Processing URL: %s", idx, len(urls), url)
            if not url.startswith(("http://", "https://")):
                msg = f"Invalid URL (must start with http:// or https://): {url}"
                logger.error("[FAILED] %s — %s", url, msg)
                results.append(RunResult(title=url, status="FAILED", detail=msg))
                errors += 1
                continue

            try:
                doc = fetch_by_url(url)
                result = _process_document(
                    doc=doc,
                    dry_run=dry_run,
                    output_dir=output_dir,
                    log_file=resolved_log,
                    state=None if dry_run else state,
                    mailer_config=mailer_config,
                    image_processor=image_processor,
                    cutoff_date=None,
                    force_send=True,
                )
                results.append(result)
            except Exception as exc:
                logger.error("[FAILED] %s — %s", url, exc)
                results.append(RunResult(title=url, status="FAILED", detail=str(exc)))
                errors += 1

    return results, errors


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_console_logging(args.verbose)

    stdin_text: str | None = None
    if not args.urls and args.file is None and not sys.stdin.isatty():
        stdin_text = sys.stdin.read()

    try:
        urls = collect_urls(args.urls, url_file=args.file, stdin_text=stdin_text)
    except OSError as exc:
        logger.error("%s", exc)
        return 1

    if not urls:
        parser.print_help()
        return 2

    try:
        results, errors = send_urls(
            urls,
            dry_run=args.dry_run,
            output_dir=args.output_dir,
            state_file=args.state_file,
            log_file=args.log_file,
            max_image_width=args.max_image_width,
            grayscale=not args.color,
        )
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    _print_console_summary(results, errors)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
