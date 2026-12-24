"""Source adapter for Paul Graham's essays (https://paulgraham.com/articles.html)."""

from __future__ import annotations

import html
import logging
import os
import re
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from bs4 import BeautifulSoup, NavigableString, Tag

from models import Article, Document
from sources.base import BaseSource, normalize_search_text

logger = logging.getLogger(__name__)

DEFAULT_MAX_RECENT_ESSAYS = 10

_SKIP_HREFS = {"index.html", "articles.html", "rss.html", "bio.html", "books.html"}
_DECORATIVE_IMG_PATTERNS = (
    "trans_1x1.gif",
    "bel-6.gif",
    "bel-7.gif",
    "bel-8.gif",
    "essays-8.gif",
    "virtvirt",
    "s.turbifycdn.com/aah/paulgraham/",
)
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DATE_LINE_RE = re.compile(
    rf"^(?:{'|'.join(_MONTHS)})\s+\d{{4}}(?:,\s*rev\..+)?$",
    re.IGNORECASE,
)


def _is_decorative_pg_image(img: Tag, essay_title: str) -> bool:
    """Identify PG's legacy layout/nav/title GIFs while preserving genuine inline diagrams."""
    src = (img.get("src") or "").lower()
    alt = (img.get("alt") or "").strip()

    if "trans_1x1" in src or "bel-6" in src or "bel-7" in src or "bel-8" in src:
        return True
    if img.get("usemap") or img.get("ismap") is not None:
        return True

    # Title banner GIF at the top of each essay (height ~18-25px, alt matches essay title)
    if alt and essay_title and alt.lower() == essay_title.lower():
        return True

    try:
        height = int(img.get("height", 0))
        width = int(img.get("width", 0))
        if (height and height <= 25) or (width and width <= 5):
            return True
    except (TypeError, ValueError):
        pass

    return False


class PaulGrahamSource(BaseSource):
    """Scrapes essays from paulgraham.com, returning one Document per essay."""

    name = "paul_graham"
    BASE_URL = "https://paulgraham.com/"
    INDEX_URL = "https://paulgraham.com/articles.html"

    def __init__(
        self,
        client: httpx.Client | None = None,
        max_recent: int | None = None,
    ) -> None:
        super().__init__(client=client)
        if max_recent is not None:
            self.max_recent = max_recent
        else:
            raw = os.getenv("PG_MAX_ARTICLES", str(DEFAULT_MAX_RECENT_ESSAYS)).strip()
            try:
                self.max_recent = max(0, int(raw))
            except ValueError:
                self.max_recent = DEFAULT_MAX_RECENT_ESSAYS

    @classmethod
    def handles_url(cls, url: str) -> bool:
        host = urlparse(url).netloc.lower()
        return host in ("paulgraham.com", "www.paulgraham.com")

    def _get_text(self, url: str) -> tuple[str, str]:
        response = self.client.get(url)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        return response.text, content_type

    @staticmethod
    def parse_index(html_text: str, base_url: str = BASE_URL) -> list[tuple[str, str]]:
        """Extract ordered (essay_url, essay_title) pairs from articles.html (newest first)."""
        soup = BeautifulSoup(html_text, "lxml")

        # PG's articles.html puts the full chronological list in a <table width="435">
        # (Table 1 has 3 featured links; Table 2 has all 230+ essays).
        candidate_tables = [t for t in soup.find_all("table") if t.get("width") == "435"]
        if candidate_tables:
            main_table = max(candidate_tables, key=lambda t: len(t.find_all("a", href=True)))
        else:
            main_table = soup.body or soup

        essays: list[tuple[str, str]] = []
        seen: set[str] = set()
        for a in main_table.find_all("a", href=True):
            href = a["href"].strip()
            title = a.get_text(" ", strip=True)
            if not href or not title or href.startswith("#") or href.startswith("mailto:"):
                continue
            href_lower = href.lower()
            if href_lower in _SKIP_HREFS:
                continue
            full_url = urljoin(base_url, href)
            if full_url not in seen:
                seen.add(full_url)
                essays.append((full_url, title))

        return essays

    @staticmethod
    def _split_into_paragraphs(td: Tag) -> list[str]:
        """Convert PG's <br><br>-separated legacy HTML inside <td> into semantic HTML blocks."""
        # Flatten redundant <font> wrappers first so we see clean inline nodes & <br>s
        for font_tag in td.find_all("font"):
            font_tag.unwrap()

        # Walk top-level children, splitting on double-<br> or block tags
        blocks: list[list[str]] = [[]]
        nodes = list(td.contents)
        i = 0
        while i < len(nodes):
            node = nodes[i]
            if isinstance(node, Tag) and node.name == "br":
                # Count consecutive <br> tags (ignoring whitespace-only NavigableStrings between them)
                br_count = 1
                j = i + 1
                while j < len(nodes):
                    nxt = nodes[j]
                    if isinstance(nxt, Tag) and nxt.name == "br":
                        br_count += 1
                        j += 1
                    elif isinstance(nxt, NavigableString) and not str(nxt).strip():
                        j += 1
                    else:
                        break
                if br_count >= 2:
                    if blocks[-1]:
                        blocks.append([])
                else:
                    blocks[-1].append("<br/>")
                i = j
                continue

            if isinstance(node, Tag) and node.name in ("p", "blockquote", "pre", "ul", "ol", "table", "hr", "h1", "h2", "h3", "div"):
                if blocks[-1]:
                    blocks.append([])
                blocks.append([str(node)])
                blocks.append([])
                i += 1
                continue

            blocks[-1].append(str(node))
            i += 1

        rendered_blocks: list[str] = []
        for parts in blocks:
            raw = "".join(parts).strip()
            if not raw:
                continue
            # Trim leading/trailing <br/> inside a paragraph block
            raw = re.sub(r"^(?:<br\s*/?>\s*)+", "", raw)
            raw = re.sub(r"(?:\s*<br\s*/?>)+$", "", raw)
            raw = raw.strip()
            if not raw:
                continue
            # Check if this block is already a block-level element
            if re.match(r"^<(?:p|blockquote|pre|ul|ol|table|hr|h[1-6]|div)\b", raw, re.IGNORECASE):
                rendered_blocks.append(raw)
            else:
                rendered_blocks.append(f"<p>{raw}</p>")
        return rendered_blocks

    @staticmethod
    def _clean_footnotes_and_notes(td: Tag) -> None:
        """Transform PG's inline [1] links and Notes anchors into clean bidirectional EPUB footnotes."""
        soup = BeautifulSoup("", "lxml")

        # 1. Inline footnote references: [<a href="#f1n">1</a>] -> <sup class="footnote-ref" id="f1r"><a href="#f1n">[1]</a></sup>
        for a in list(td.find_all("a", href=True)):
            href = a["href"].strip()
            match = re.match(r"^#(f\d+n)$", href)
            if not match:
                continue
            target_id = match.group(1)
            ref_id = target_id[:-1] + "r"  # f1n -> f1r
            num = a.get_text(strip=True)

            # Remove surrounding literal '[' and ']' from adjacent text nodes if present
            prev = a.previous_sibling
            nxt = a.next_sibling
            if isinstance(prev, NavigableString) and str(prev).endswith("["):
                prev.replace_with(str(prev)[:-1])
            if isinstance(nxt, NavigableString) and str(nxt).startswith("]"):
                nxt.replace_with(str(nxt)[1:])

            sup = soup.new_tag("sup", attrs={"class": "footnote-ref", "id": ref_id})
            new_a = soup.new_tag("a", href=f"#{target_id}")
            new_a.string = f"[{num}]"
            sup.append(new_a)
            a.replace_with(sup)

        # 2. Footnote target anchors: [<a name="f1n">1</a>] -> <a class="footnote-backref" id="f1n" href="#f1r">[1]</a>
        for a in list(td.find_all("a")):
            anchor_name = (a.get("name") or a.get("id") or "").strip()
            match = re.match(r"^(f\d+n)$", anchor_name)
            if not match:
                continue
            target_id = match.group(1)
            ref_id = target_id[:-1] + "r"
            num = a.get_text(strip=True)

            prev = a.previous_sibling
            nxt = a.next_sibling
            if isinstance(prev, NavigableString) and str(prev).endswith("["):
                prev.replace_with(str(prev)[:-1])
            if isinstance(nxt, NavigableString) and str(nxt).startswith("]"):
                nxt.replace_with(str(nxt)[1:])

            new_a = soup.new_tag(
                "a",
                attrs={"id": target_id, "href": f"#{ref_id}", "class": "footnote-target"},
            )
            new_a.string = f"[{num}]"
            a.replace_with(new_a)

    @staticmethod
    def parse_essay(
        content_text: str,
        url: str,
        fallback_title: str = "",
        content_type: str = "text/html",
    ) -> Document:
        """Parse a Paul Graham essay (HTML or plain text) into a Document."""
        if "text/plain" in content_type or url.lower().endswith(".txt"):
            title = fallback_title or urlparse(url).path.rsplit("/", 1)[-1]
            paragraphs = [
                f"<p>{html.escape(p.strip())}</p>"
                for p in re.split(r"\n\s*\n", content_text)
                if p.strip()
            ]
            article = Article(
                title=title,
                author="Paul Graham",
                html_content="\n".join(paragraphs),
                url=url,
            )
            return Document(
                id=url,
                title=f"Paul Graham - {title}",
                author="Paul Graham",
                articles=[article],
                source=PaulGrahamSource.name,
                url=url,
            )

        soup = BeautifulSoup(content_text, "lxml")

        # Title
        title = ""
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
        if not title:
            title = fallback_title or "Untitled Essay"

        # Locate the 435px essay table (standard across paulgraham.com essays)
        essay_td: Tag | None = None
        tables_435 = [t for t in soup.find_all("table") if t.get("width") == "435"]
        if tables_435:
            best_table = max(tables_435, key=lambda t: len(t.get_text(strip=True)))
            essay_td = best_table.find("td")

        date_str = ""
        html_content = ""

        if essay_td is not None:
            # Clone the essay cell to avoid side effects
            cell_soup = BeautifulSoup(str(essay_td), "lxml")
            td = cell_soup.find("td") or cell_soup.body or cell_soup

            # Remove scripts, styles, and decorative/nav/title GIFs
            for bad in td.find_all(["script", "style", "map"]):
                bad.decompose()
            for img in list(td.find_all("img")):
                if _is_decorative_pg_image(img, title):
                    img.decompose()

            # Clean footnotes before paragraph splitting
            PaulGrahamSource._clean_footnotes_and_notes(td)

            blocks = PaulGrahamSource._split_into_paragraphs(td)

            # Extract leading date line (e.g. "<p>September 2026</p>")
            if blocks:
                first_text = BeautifulSoup(blocks[0], "lxml").get_text(" ", strip=True)
                if _DATE_LINE_RE.match(first_text):
                    date_str = first_text
                    blocks = blocks[1:]

            # Turn standalone "<p><b>Notes</b></p>" into a clean section heading
            normalized_blocks: list[str] = []
            for block in blocks:
                text_only = BeautifulSoup(block, "lxml").get_text(" ", strip=True)
                if text_only == "Notes" and ("<b>Notes</b>" in block or "<strong>Notes</strong>" in block):
                    normalized_blocks.append('<hr/><h2 id="notes">Notes</h2>')
                else:
                    normalized_blocks.append(block)

            html_content = "\n".join(normalized_blocks)
        else:
            extracted = trafilatura.extract(
                content_text,
                url=url,
                output_format="html",
                include_images=True,
                include_links=True,
                include_tables=True,
            )
            html_content = extracted or ""

        img_soup = BeautifulSoup(html_content, "lxml")
        image_urls = [
            urljoin(url, img["src"])
            for img in img_soup.find_all("img", src=True)
            if img.get("src") and not str(img["src"]).startswith("data:")
        ]

        article = Article(
            title=title,
            author="Paul Graham",
            html_content=html_content,
            url=url,
            images=image_urls,
        )
        return Document(
            id=url,
            title=f"Paul Graham - {title}",
            author="Paul Graham",
            date=date_str,
            articles=[article],
            source=PaulGrahamSource.name,
            url=url,
        )

    def fetch_url(self, url: str, fallback_title: str = "") -> Document:
        logger.info("Fetching Paul Graham essay: %s", url)
        text, content_type = self._get_text(url)
        return self.parse_essay(text, url=url, fallback_title=fallback_title, content_type=content_type)

    def list_all_ids(self) -> list[str]:
        index_html, _ = self._get_text(self.INDEX_URL)
        return [url for url, _ in self.parse_index(index_html, base_url=self.BASE_URL)]

    @staticmethod
    def match_index(essays: list[tuple[str, str]], query: str) -> list[tuple[str, str]]:
        """Rank (url, title) matches for a PG slug (e.g. 'greatwork') or title substring."""
        q = normalize_search_text(query)
        q_slug = q.removesuffix(".html")
        if not q:
            return []

        exact: list[tuple[str, str]] = []
        partial: list[tuple[str, str]] = []
        for url, title in essays:
            filename = urlparse(url).path.rsplit("/", 1)[-1].lower()
            slug = filename.removesuffix(".html")
            norm_title = normalize_search_text(title)
            if q in (norm_title, filename) or q_slug == slug:
                exact.append((url, title))
            elif q in norm_title or q_slug in slug:
                partial.append((url, title))

        return exact + partial

    def search(self, query: str) -> list[tuple[str, str]]:
        """Search Paul Graham's essay index by title or slug."""
        index_html, _ = self._get_text(self.INDEX_URL)
        essays = self.parse_index(index_html, base_url=self.BASE_URL)
        return self.match_index(essays, query)

    def fetch_new(self, seen_ids: set[str], limit: int | None = None) -> list[Document]:
        index_html, _ = self._get_text(self.INDEX_URL)
        all_essays = self.parse_index(index_html, base_url=self.BASE_URL)
        if self.max_recent > 0:
            all_essays = all_essays[: self.max_recent]
        unseen = [(url, title) for url, title in all_essays if url not in seen_ids]

        if limit is not None:
            unseen = unseen[: max(0, limit)]

        if not unseen:
            logger.info("No new Paul Graham essays found.")
            return []

        documents: list[Document] = []
        for idx, (url, title) in enumerate(unseen, start=1):
            logger.info("  [%d/%d] Scraping PG essay: %s (%s)", idx, len(unseen), title, url)
            try:
                documents.append(self.fetch_url(url, fallback_title=title))
            except Exception as exc:
                logger.warning("Failed to scrape Paul Graham essay %s: %s", url, exc)
        return documents
