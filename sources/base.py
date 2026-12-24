"""Shared BaseSource interface for web content scrapers."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

import httpx

from images import DEFAULT_USER_AGENT
from models import Document


def normalize_search_text(text: str) -> str:
    """Normalize quotes, case, and whitespace for forgiving title/slug matching."""
    cleaned = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def create_http_client(timeout: float = 25.0) -> httpx.Client:
    """Create a configured httpx.Client with redirects and a clear User-Agent."""
    return httpx.Client(
        follow_redirects=True,
        timeout=timeout,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )


class BaseSource(ABC):
    """Abstract base class for all content source adapters."""

    name: str = ""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self._owns_client = client is None
        self.client = client or create_http_client()

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> BaseSource:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @abstractmethod
    def fetch_new(self, seen_ids: set[str], limit: int | None = None) -> list[Document]:
        """Return new Document objects whose IDs are not in seen_ids."""

    @abstractmethod
    def list_all_ids(self) -> list[str]:
        """Return all currently published Document IDs for --seed without full scraping."""

    @abstractmethod
    def fetch_url(self, url: str) -> Document:
        """Scrape a specific issue or article URL into a single Document."""

    def search(self, query: str) -> list[tuple[str, str]]:
        """Search this source's catalog for matching (url, title) pairs."""
        return []

    @classmethod
    def handles_url(cls, url: str) -> bool:
        """Return True if this source adapter knows how to scrape the given URL."""
        return False
