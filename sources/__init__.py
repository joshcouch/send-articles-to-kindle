"""Source adapter registry and URL dispatch helpers."""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from bs4 import BeautifulSoup

from models import Article, Document
from sources.base import BaseSource, create_http_client
from sources.paul_graham import PaulGrahamSource
from sources.works_in_progress import WorksInProgressSource

SOURCES: dict[str, type[BaseSource]] = {
    WorksInProgressSource.name: WorksInProgressSource,
    PaulGrahamSource.name: PaulGrahamSource,
}


def fetch_generic_url(url: str, client: httpx.Client | None = None) -> Document:
    """Fallback scraper for arbitrary article URLs using trafilatura."""
    owns_client = client is None
    http = client or create_http_client()
    try:
        response = http.get(url)
        response.raise_for_status()
        html_text = response.text
    finally:
        if owns_client:
            http.close()

    extracted = trafilatura.extract(
        html_text,
        url=url,
        output_format="html",
        include_images=True,
        include_links=True,
        include_tables=True,
    )
    if not extracted or not extracted.strip():
        raise ValueError(f"Could not extract readable article content from {url}")

    meta = trafilatura.extract_metadata(html_text, default_url=url)
    title = meta.title.strip() if meta and meta.title else ""
    if not title:
        page_soup = BeautifulSoup(html_text, "lxml")
        if page_soup.title and page_soup.title.string:
            title = page_soup.title.string.strip()
        elif page_soup.find("h1"):
            title = page_soup.find("h1").get_text(" ", strip=True)
    title = title or urlparse(url).netloc

    author = (meta.author.strip() if meta and meta.author else "") or urlparse(url).netloc
    date_str = meta.date.strip() if meta and meta.date else ""

    html_content = extracted
    soup = BeautifulSoup(html_content, "lxml")
    images = [
        urljoin(url, img["src"])
        for img in soup.find_all("img", src=True)
        if img.get("src") and not str(img["src"]).startswith("data:")
    ]
    article = Article(
        title=title,
        author=author,
        html_content=html_content,
        url=url,
        images=images,
    )
    return Document(
        id=url,
        title=title,
        author=author,
        date=date_str,
        articles=[article],
        source="custom",
        url=url,
    )


def fetch_by_url(url: str, client: httpx.Client | None = None) -> Document:
    """Dispatch a URL to the matching source adapter, or fall back to generic extraction."""
    for source_cls in SOURCES.values():
        if source_cls.handles_url(url):
            with source_cls(client=client) as source:
                return source.fetch_url(url)
    return fetch_generic_url(url, client=client)


def resolve_include(
    query: str,
    source_names: list[str] | None = None,
    client: httpx.Client | None = None,
) -> Document:
    """Resolve a URL, slug, or title query into a scraped Document."""
    trimmed = query.strip()
    if trimmed.startswith(("http://", "https://")):
        return fetch_by_url(trimmed, client=client)

    names = source_names or list(SOURCES.keys())
    matches: list[tuple[str, str, str]] = []
    for name in names:
        source_cls = SOURCES[name]
        with source_cls(client=client) as source:
            for url, title in source.search(trimmed):
                matches.append((name, url, title))

    if not matches:
        raise ValueError(
            f"No article or issue matching {query!r} found in {', '.join(names)}. "
            "You can also pass a full URL directly."
        )

    best_source, best_url, best_title = matches[0]
    if len(matches) > 1:
        others = ", ".join(f"{t!r} ({u})" for _, u, t in matches[1:4])
        # Pick the top-ranked match (exact matches are ordered first)
        import logging

        logging.getLogger(__name__).info(
            "Selected best match for %r: %r (%s); other matches: %s",
            query,
            best_title,
            best_url,
            others,
        )

    with SOURCES[best_source](client=client) as source:
        return source.fetch_url(best_url)


__all__ = [
    "BaseSource",
    "PaulGrahamSource",
    "SOURCES",
    "WorksInProgressSource",
    "fetch_by_url",
    "fetch_generic_url",
    "resolve_include",
]
