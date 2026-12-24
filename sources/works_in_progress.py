"""Source adapter for Works in Progress magazine (https://worksinprogress.co/)."""

from __future__ import annotations

import logging
import re
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup, Tag

from models import Article, Document
from sources.base import BaseSource, normalize_search_text

logger = logging.getLogger(__name__)

_ISSUE_PATH_RE = re.compile(r"^/(?:issue-(\d+)|special-issue)/?$", re.IGNORECASE)
_EXCLUDED_ARTICLE_SLUGS = {
    "how-to-write-for-works-in-progress",
    "editor-role",
}
_STRIP_SELECTORS = (
    ".magazine-cta-inline",
    ".newsletter-signup",
    ".single-article__content-share-snippet",
    ".single-article__related-articles",
    ".article-header__head-social-media",
    "script",
    "style",
    "form",
    "noscript",
    "svg",
)


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path if parsed.path.endswith("/") else f"{parsed.path}/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _issue_sort_key(issue_url: str) -> tuple[int, int]:
    """Sort numbered issues descending (highest issue number first), special issues after."""
    path = urlparse(issue_url).path
    match = _ISSUE_PATH_RE.match(path)
    if match and match.group(1):
        return (1, int(match.group(1)))
    return (0, 0)


def _issue_label_from_url(issue_url: str) -> str:
    path = urlparse(issue_url).path.strip("/")
    match = re.match(r"^issue-(\d+)$", path, re.IGNORECASE)
    if match:
        return f"Issue {int(match.group(1))}"
    if path.lower() == "special-issue":
        return "Special Issue"
    return path.replace("-", " ").title()


class WorksInProgressSource(BaseSource):
    """Scrapes full issues (or individual articles via --url) from Works in Progress."""

    name = "works_in_progress"
    BASE_URL = "https://worksinprogress.co/"
    ARCHIVE_URL = "https://worksinprogress.co/archive/"

    @classmethod
    def handles_url(cls, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return host in ("worksinprogress.co", "www.worksinprogress.co")

    def _get_html(self, url: str) -> str:
        response = self.client.get(url)
        response.raise_for_status()
        return response.text

    @staticmethod
    def extract_issue_urls(html_text: str, base_url: str = BASE_URL) -> list[str]:
        """Extract canonical issue URLs (newest first) from a Works in Progress page."""
        soup = BeautifulSoup(html_text, "lxml")
        found: set[str] = set()
        for a in soup.find_all("a", href=True):
            full = urljoin(base_url, a["href"])
            parsed = urlparse(full)
            if parsed.netloc.lower() not in ("worksinprogress.co", "www.worksinprogress.co"):
                continue
            if _ISSUE_PATH_RE.match(parsed.path):
                found.add(_normalize_url(full))
        return sorted(found, key=_issue_sort_key, reverse=True)

    @staticmethod
    def parse_issue_page(html_text: str, issue_url: str) -> tuple[str, list[str]]:
        """Extract (issue_title, list_of_article_urls) from an issue index page."""
        soup = BeautifulSoup(html_text, "lxml")

        title_el = soup.select_one("h1.issue-card__title-bar-text") or soup.find("h1")
        issue_label = title_el.get_text(" ", strip=True) if title_el else ""
        if not issue_label:
            issue_label = _issue_label_from_url(issue_url)
        # Normalize e.g. "Issue 09" -> "Issue 9" or keep clean "Issue 26"
        num_match = re.match(r"^Issue\s+0*(\d+)$", issue_label, re.IGNORECASE)
        if num_match:
            issue_label = f"Issue {int(num_match.group(1))}"

        # Search inside <main> (avoiding site header/footer nav links)
        container = soup.find("main") or soup.body or soup
        for chrome in container.find_all(["header", "footer", "nav"]):
            # Keep article-card__head headers inside cards; only skip site-level chrome
            classes = " ".join(chrome.get("class", []))
            if "site-header" in classes or "site-footer" in classes or chrome.name == "nav":
                chrome.decompose()

        article_urls: list[str] = []
        seen: set[str] = set()
        for a in container.find_all("a", href=True):
            full = urljoin(issue_url, a["href"])
            parsed = urlparse(full)
            if parsed.netloc.lower() not in ("worksinprogress.co", "www.worksinprogress.co"):
                continue
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 2 and parts[0] == "issue":
                slug = parts[1].lower()
                if slug in _EXCLUDED_ARTICLE_SLUGS:
                    continue
                canonical = _normalize_url(full)
                if canonical not in seen:
                    seen.add(canonical)
                    article_urls.append(canonical)

        return issue_label, article_urls

    @staticmethod
    def parse_article(html_text: str, article_url: str) -> tuple[Article, str]:
        """Parse a Works in Progress article page into (Article, date_str)."""
        soup = BeautifulSoup(html_text, "lxml")

        # Title
        title_el = soup.select_one("h1.article-header__head-title") or soup.find("h1")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title:
            og_title = soup.find("meta", attrs={"property": "og:title"})
            if og_title and og_title.get("content"):
                title = str(og_title["content"])
            elif soup.title and soup.title.string:
                title = soup.title.string
            title = re.sub(r"\s*[-–|]\s*Works in Progress.*$", "", title).strip()
        title = title or "Untitled Article"

        # Authors
        author_links = soup.select(".article-header__head-label .author-link")
        authors = [a.get_text(" ", strip=True) for a in author_links if a.get_text(strip=True)]
        if authors:
            author = ", ".join(dict.fromkeys(authors))
        else:
            meta_author = soup.find("meta", attrs={"name": "author"})
            author = str(meta_author["content"]).strip() if meta_author and meta_author.get("content") else "Works in Progress"

        # Date
        date_el = soup.select_one(".article-header__head-date")
        date_str = date_el.get_text(" ", strip=True) if date_el else ""

        # Featured image (optional hero illustration)
        featured_html = ""
        header = soup.select_one("header.single-article__header-wrapper, header.article-header")
        if header:
            hero_img = header.find("img")
            if hero_img and hero_img.get("src"):
                alt = hero_img.get("alt", "")
                src = hero_img["src"]
                featured_html = (
                    f'<figure class="featured-image"><img src="{src}" alt="{alt}"/></figure>'
                )

        # Main article body
        content_container = soup.select_one(
            ".single-article__article-content"
        ) or soup.select_one("article.single-article__article")

        body_parts: list[str] = []
        if featured_html:
            body_parts.append(featured_html)

        if content_container is not None:
            # Work on a fresh fragment clone so we don't mutate references outside
            body_soup = BeautifulSoup(str(content_container), "lxml")
            root = body_soup.body or body_soup

            for selector in _STRIP_SELECTORS:
                for el in root.select(selector):
                    el.decompose()

            # Convert WIP interactive footnote buttons into clean EPUB jump links
            for sup in root.select("sup.article-reference"):
                ref_id = sup.get("id") or ""
                btn = sup.find("button")
                target_id = btn.get("data-jump-to") if btn else ""
                label = sup.get_text(strip=True)
                sup.clear()
                sup["class"] = ["footnote-ref"]
                if ref_id:
                    sup["id"] = ref_id
                link = body_soup.new_tag("a", href=f"#{target_id}" if target_id else "#notes")
                link.string = f"[{label}]"
                sup.append(link)

            # Remove any remaining non-footnote buttons
            for btn in root.find_all("button"):
                btn.decompose()

            # Ensure figures whose captions only live in descriptive alt text render cleanly
            for fig in root.find_all("figure"):
                img = fig.find("img")
                caption = fig.find("figcaption")
                if img and caption is None:
                    alt_text = (img.get("alt") or "").strip()
                    if len(alt_text) > 15:
                        fc = body_soup.new_tag("figcaption")
                        fc.string = alt_text
                        fig.append(fc)

            body_parts.append("".join(str(child) for child in root.contents))

            # Append footnotes / references from the side column
            ref_items = soup.select(".single-article__references .single-article__references-item")
            if ref_items:
                notes_html = WorksInProgressSource._build_notes_section(ref_items)
                if notes_html:
                    body_parts.append(notes_html)

            # Append author bio if present
            bio_el = soup.select_one(".single-article__article-footer-footnote")
            if bio_el:
                bio_text = bio_el.get_text(" ", strip=True)
                if bio_text:
                    bio_soup = BeautifulSoup(str(bio_el), "lxml")
                    for s_el in bio_soup.select("script, style, svg"):
                        s_el.decompose()
                    inner = "".join(str(c) for c in (bio_soup.body or bio_soup).contents)
                    body_parts.append(f'<div class="author-bio">{inner}</div>')
        else:
            # Fallback to trafilatura if site layout changes
            extracted = trafilatura.extract(
                html_text,
                url=article_url,
                output_format="html",
                include_images=True,
                include_links=True,
                include_tables=True,
            )
            if extracted:
                body_parts.append(extracted)

        html_content = "\n".join(body_parts)

        # Collect image URLs referenced in the extracted HTML
        img_soup = BeautifulSoup(html_content, "lxml")
        image_urls = [
            urljoin(article_url, img["src"])
            for img in img_soup.find_all("img", src=True)
            if img.get("src") and not str(img["src"]).startswith("data:")
        ]

        article = Article(
            title=title,
            author=author,
            html_content=html_content,
            url=article_url,
            images=image_urls,
        )
        return article, date_str

    @staticmethod
    def _build_notes_section(ref_items: list[Tag]) -> str:
        items_html: list[str] = []
        for idx, item in enumerate(ref_items, start=1):
            item_id = item.get("id") or f"reference-item-{idx}"
            btn = item.find("button", attrs={"data-jump-to": True})
            back_target = btn["data-jump-to"] if btn else f"ref-{idx}"
            text_div = item.select_one(".reference__text")
            if text_div is None:
                continue
            # Clone and strip inline style spans
            frag = BeautifulSoup(str(text_div), "lxml")
            inner_div = frag.find("div") or frag.body or frag
            for span in inner_div.find_all("span"):
                span.unwrap()
            # Append backref inside the last paragraph if possible
            last_p = inner_div.find_all("p")[-1] if inner_div.find_all("p") else None
            backref = frag.new_tag("a", href=f"#{back_target}", attrs={"class": "footnote-backref"})
            backref.string = "↩"
            if last_p is not None:
                last_p.append(" ")
                last_p.append(backref)
            else:
                inner_div.append(" ")
                inner_div.append(backref)

            inner_html = "".join(str(c) for c in inner_div.contents)
            items_html.append(f'<li id="{item_id}">{inner_html}</li>')

        if not items_html:
            return ""
        return (
            '<section class="notes">\n'
            "<h2>Notes</h2>\n"
            '<ol class="footnotes">\n'
            + "\n".join(items_html)
            + "\n</ol>\n</section>"
        )

    def fetch_issue(self, issue_url: str) -> Document:
        """Fetch an entire issue index and all its articles into one Document."""
        canonical_issue_url = _normalize_url(issue_url)
        logger.info("Fetching Works in Progress issue: %s", canonical_issue_url)
        issue_html = self._get_html(canonical_issue_url)
        issue_label, article_urls = self.parse_issue_page(issue_html, canonical_issue_url)
        if not article_urls:
            raise ValueError(f"No articles found on Works in Progress issue page: {canonical_issue_url}")

        articles: list[Article] = []
        issue_date = ""
        for idx, art_url in enumerate(article_urls, start=1):
            logger.info("  [%d/%d] Scraping article: %s", idx, len(article_urls), art_url)
            try:
                art_html = self._get_html(art_url)
                article, art_date = self.parse_article(art_html, art_url)
                articles.append(article)
                if not issue_date and art_date:
                    issue_date = art_date
            except Exception as exc:
                logger.warning("Failed to scrape article %s: %s", art_url, exc)

        if not articles:
            raise RuntimeError(f"Failed to scrape any articles from {canonical_issue_url}")

        return Document(
            id=canonical_issue_url,
            title=f"Works in Progress - {issue_label}",
            author="Works in Progress",
            date=issue_date,
            articles=articles,
            source=self.name,
            url=canonical_issue_url,
        )

    def fetch_single_article(self, article_url: str) -> Document:
        """Fetch a single Works in Progress article into a Document."""
        canonical_url = _normalize_url(article_url)
        logger.info("Fetching Works in Progress article: %s", canonical_url)
        art_html = self._get_html(canonical_url)
        article, art_date = self.parse_article(art_html, canonical_url)
        return Document(
            id=canonical_url,
            title=f"Works in Progress - {article.title}",
            author=article.author or "Works in Progress",
            date=art_date,
            articles=[article],
            source=self.name,
            url=canonical_url,
        )

    def fetch_url(self, url: str) -> Document:
        parsed = urlparse(url)
        if _ISSUE_PATH_RE.match(parsed.path):
            return self.fetch_issue(url)
        return self.fetch_single_article(url)

    def list_all_ids(self) -> list[str]:
        """List all published Works in Progress issue URLs (newest first)."""
        issue_urls: set[str] = set()
        last_exc: Exception | None = None
        for index_url in (self.BASE_URL, self.ARCHIVE_URL):
            try:
                html_text = self._get_html(index_url)
                issue_urls.update(self.extract_issue_urls(html_text, base_url=index_url))
            except Exception as exc:
                last_exc = exc
                logger.warning("Could not fetch %s while listing issues: %s", index_url, exc)
        if not issue_urls and last_exc is not None:
            raise last_exc
        return sorted(issue_urls, key=_issue_sort_key, reverse=True)

    @staticmethod
    def extract_catalog(html_text: str, base_url: str = BASE_URL) -> list[tuple[str, str]]:
        """Extract all (url, title) pairs for issues and articles from a WIP index page."""
        soup = BeautifulSoup(html_text, "lxml")
        catalog: dict[str, str] = {}

        for a in soup.find_all("a", href=True):
            full = urljoin(base_url, a["href"])
            parsed = urlparse(full)
            if parsed.netloc.lower() not in ("worksinprogress.co", "www.worksinprogress.co"):
                continue

            if _ISSUE_PATH_RE.match(parsed.path):
                canonical = _normalize_url(full)
                catalog.setdefault(canonical, _issue_label_from_url(canonical))
                continue

            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 2 and parts[0] == "issue":
                slug = parts[1].lower()
                if slug in _EXCLUDED_ARTICLE_SLUGS:
                    continue
                canonical = _normalize_url(full)
                text = a.get_text(" ", strip=True)
                # Prefer descriptive title text over generic CTA text like "Read more" or empty links
                if text and text.lower() not in ("read now", "read more", "read more →"):
                    existing = catalog.get(canonical, "")
                    if len(text) > len(existing):
                        catalog[canonical] = text
                else:
                    catalog.setdefault(canonical, slug.replace("-", " ").title())

        return list(catalog.items())

    @staticmethod
    def match_catalog(catalog: list[tuple[str, str]], query: str) -> list[tuple[str, str]]:
        """Rank (url, title) matches for a query (slug, issue label, or title substring)."""
        q = normalize_search_text(query).strip("/")
        if not q:
            return []

        exact: list[tuple[str, str]] = []
        partial: list[tuple[str, str]] = []
        for url, title in catalog:
            slug = urlparse(url).path.strip("/").rsplit("/", 1)[-1].lower()
            norm_title = normalize_search_text(title)
            if q in (slug, norm_title, f"issue-{q}", q.replace(" ", "-")):
                exact.append((url, title))
            elif q in norm_title or q in slug:
                partial.append((url, title))

        return exact + partial

    def search(self, query: str) -> list[tuple[str, str]]:
        """Search Works in Progress issues and articles by title, issue number, or slug."""
        html_text = self._get_html(self.BASE_URL)
        catalog = self.extract_catalog(html_text, base_url=self.BASE_URL)
        return self.match_catalog(catalog, query)

    def fetch_new(self, seen_ids: set[str], limit: int | None = None) -> list[Document]:
        """Check worksinprogress.co for the most recent issue; scrape it if unseen."""
        home_html = self._get_html(self.BASE_URL)
        issue_urls = self.extract_issue_urls(home_html, base_url=self.BASE_URL)
        if not issue_urls:
            archive_html = self._get_html(self.ARCHIVE_URL)
            issue_urls = self.extract_issue_urls(archive_html, base_url=self.ARCHIVE_URL)
        if not issue_urls:
            logger.warning("Could not locate any Works in Progress issues.")
            return []

        latest_issue_url = issue_urls[0]
        if latest_issue_url in seen_ids:
            logger.info("Latest Works in Progress issue already seen: %s", latest_issue_url)
            return []

        if limit is not None and limit <= 0:
            return []

        return [self.fetch_issue(latest_issue_url)]
