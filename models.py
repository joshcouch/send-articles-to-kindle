"""Core data models and publication date recency helpers."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass, field

from dateutil import parser as dateutil_parser

_MONTH_YEAR_ONLY_RE = re.compile(
    r"^(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})$",
    re.IGNORECASE,
)


@dataclass
class Article:
    """A single article or essay chapter inside a Document."""

    title: str
    author: str = ""
    html_content: str = ""
    url: str = ""
    subtitle: str = ""
    images: list[str] = field(default_factory=list)


@dataclass
class Document:
    """A self-contained publication unit that compiles into one EPUB file."""

    id: str
    title: str
    author: str
    date: str = ""
    articles: list[Article] = field(default_factory=list)
    source: str = ""
    url: str = ""
    description: str = ""


def parse_document_date(date_str: str) -> dt.date | None:
    """Parse human-readable publication dates like '12th October 2026' or 'September 2026'.

    For month-and-year-only dates (e.g. 'September 2026' on Paul Graham essays),
    uses the last day of that month so recent essays are not prematurely excluded.
    """
    if not date_str or not date_str.strip():
        return None

    # Strip trailing revision notes like ", rev. June 2010"
    cleaned = re.split(r",?\s*rev\.?", date_str.strip(), maxsplit=1, flags=re.IGNORECASE)[0].strip()
    if not cleaned:
        return None

    my_match = _MONTH_YEAR_ONLY_RE.match(cleaned)
    if my_match:
        parsed = dateutil_parser.parse(f"1 {cleaned}")
        last_day = calendar.monthrange(parsed.year, parsed.month)[1]
        return dt.date(parsed.year, parsed.month, last_day)

    try:
        parsed = dateutil_parser.parse(cleaned, fuzzy=True)
        return parsed.date()
    except (ValueError, OverflowError):
        return None


def is_document_recent(
    date_str: str,
    cutoff_date: dt.date | None,
) -> bool:
    """Return True if the document's date is on/after cutoff_date (or if no cutoff/date)."""
    if cutoff_date is None:
        return True
    parsed = parse_document_date(date_str)
    if parsed is None:
        return True
    return parsed >= cutoff_date
