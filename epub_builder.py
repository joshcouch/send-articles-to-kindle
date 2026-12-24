"""EPUB generation with clean e-ink typography, TOC (NCX + Nav), and embedded images."""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path

from bs4 import BeautifulSoup, Comment
from ebooklib import epub

from images import ImageProcessor, ProcessedImage
from models import Article, Document

logger = logging.getLogger(__name__)

EPUB_CSS = """\
@charset "utf-8";

body {
    line-height: 1.55;
    margin: 0;
    padding: 0 0.4em;
    color: #111111;
}

h1, h2, h3, h4 {
    line-height: 1.25;
    margin-top: 1.4em;
    margin-bottom: 0.5em;
    page-break-after: avoid;
    break-after: avoid;
}

h1.article-title {
    font-size: 1.7em;
    margin-top: 0.4em;
    margin-bottom: 0.3em;
}

.article-subtitle {
    font-size: 1.05em;
    font-style: italic;
    color: #444444;
    margin-top: 0;
    margin-bottom: 0.8em;
}

.article-meta {
    font-size: 0.9em;
    color: #555555;
    margin-top: 0;
    margin-bottom: 1.4em;
    padding-bottom: 0.6em;
    border-bottom: 1px solid #cccccc;
}

p {
    margin: 0 0 0.9em 0;
    text-align: left;
}

blockquote {
    margin: 1em 0 1em 1em;
    padding: 0.2em 0 0.2em 0.9em;
    border-left: 3px solid #888888;
    font-style: italic;
}

figure {
    margin: 1.2em 0;
    padding: 0;
    text-align: center;
    page-break-inside: avoid;
    break-inside: avoid;
}

img {
    max-width: 100%;
    height: auto;
    display: block;
    margin: 0.6em auto;
}

figcaption {
    font-size: 0.85em;
    font-style: italic;
    color: #444444;
    margin-top: 0.4em;
    text-align: center;
}

table {
    border-collapse: collapse;
    width: 100%;
    margin: 1em 0;
    font-size: 0.9em;
}

th, td {
    border: 1px solid #bbbbbb;
    padding: 0.4em 0.5em;
    text-align: left;
}

th {
    background-color: #f0f0f0;
    font-weight: bold;
}

pre, code {
    font-family: monospace;
    font-size: 0.9em;
}

pre {
    white-space: pre-wrap;
    margin: 1em 0;
    padding: 0.6em;
    border: 1px solid #dddddd;
}

hr {
    border: 0;
    border-top: 1px solid #cccccc;
    margin: 1.5em 0;
}

sup.footnote-ref {
    font-size: 0.75em;
    line-height: 0;
    vertical-align: super;
}

sup.footnote-ref a {
    text-decoration: none;
}

section.notes {
    margin-top: 2em;
    padding-top: 1em;
    border-top: 1px solid #cccccc;
    font-size: 0.9em;
}

section.notes h2 {
    font-size: 1.15em;
    margin-top: 0;
}

ol.footnotes {
    padding-left: 1.4em;
}

ol.footnotes li {
    margin-bottom: 0.6em;
}

a.footnote-backref {
    text-decoration: none;
    margin-left: 0.3em;
}

.author-bio {
    margin-top: 1.6em;
    padding-top: 0.8em;
    border-top: 1px solid #dddddd;
    font-size: 0.9em;
    font-style: italic;
    color: #444444;
}

.title-page {
    margin-top: 2em;
}

.title-page h1 {
    font-size: 2em;
    margin-bottom: 0.3em;
}

.title-page .pub-meta {
    font-size: 1em;
    color: #444444;
    margin-bottom: 1.5em;
}

.title-page ol.issue-toc {
    padding-left: 1.4em;
}

.title-page ol.issue-toc li {
    margin-bottom: 0.5em;
}
"""

_UNSAFE_TAGS = ("script", "style", "iframe", "noscript", "form", "input", "svg", "canvas", "audio", "video")
_ALLOWED_ATTRS = {
    "a": {"href", "id", "name", "title", "class"},
    "img": {"src", "alt", "title", "class"},
    "ol": {"start", "class", "id"},
    "li": {"id", "value", "class"},
    "td": {"colspan", "rowspan", "class"},
    "th": {"colspan", "rowspan", "class"},
    "sup": {"id", "class"},
    "sub": {"id", "class"},
    "p": {"id", "class"},
    "div": {"id", "class"},
    "section": {"id", "class"},
    "span": {"id", "class"},
    "h1": {"id", "class"},
    "h2": {"id", "class"},
    "h3": {"id", "class"},
    "h4": {"id", "class"},
    "figure": {"id", "class"},
    "figcaption": {"class"},
    "blockquote": {"class"},
    "table": {"class"},
    "pre": {"class"},
    "code": {"class"},
}


def sanitize_filename(title: str, max_length: int = 140) -> str:
    """Turn a Document title into a clean, cross-platform .epub filename."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    if not cleaned:
        cleaned = "document"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .-_")
    return f"{cleaned}.epub"


def sanitize_html_fragment(html_content: str) -> str:
    """Clean an HTML fragment so it serializes to valid, Kindle-friendly XHTML."""
    soup = BeautifulSoup(html_content, "lxml")
    body = soup.body or soup

    # Strip HTML comments (ebooklib's get_pages() crashes on lxml Comment nodes)
    for comment in body.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    for tag_name in _UNSAFE_TAGS:
        for tag in body.find_all(tag_name):
            tag.decompose()

    # Unwrap legacy <font> tags so Kindle controls typography cleanly
    for font_tag in body.find_all("font"):
        font_tag.unwrap()

    for tag in body.find_all(True):
        allowed = _ALLOWED_ATTRS.get(tag.name, {"id", "class"})
        new_attrs = {}
        for attr, val in list(tag.attrs.items()):
            if attr in allowed:
                new_attrs[attr] = val
        # Ensure XHTML anchors with name also have id for EPUB 3 / Kindle jump links
        if tag.name == "a" and "name" in new_attrs and "id" not in new_attrs:
            new_attrs["id"] = new_attrs["name"]
        tag.attrs = new_attrs

    return "".join(str(child) for child in body.contents)


def _render_chapter_xhtml(article: Article, body_html: str, date: str = "") -> str:
    title_esc = html.escape(article.title or "Untitled")
    parts = [f'<h1 class="article-title">{title_esc}</h1>']
    if article.subtitle:
        parts.append(f'<p class="article-subtitle">{html.escape(article.subtitle)}</p>')

    meta_bits: list[str] = []
    if article.author:
        meta_bits.append(f"By {html.escape(article.author)}")
    if date:
        meta_bits.append(html.escape(date))
    if meta_bits:
        parts.append(f'<p class="article-meta">{" &middot; ".join(meta_bits)}</p>')

    parts.append(body_html)

    content = "\n".join(parts)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">\n'
        "<head>\n"
        f"  <title>{title_esc}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style/main.css" />\n'
        "</head>\n"
        "<body>\n"
        f"{content}\n"
        "</body>\n"
        "</html>\n"
    )


def _render_title_page_xhtml(document: Document, chapter_filenames: list[tuple[str, Article]]) -> str:
    title_esc = html.escape(document.title)
    meta_bits = [html.escape(document.author)] if document.author else []
    if document.date:
        meta_bits.append(html.escape(document.date))
    meta_html = f'<p class="pub-meta">{" &middot; ".join(meta_bits)}</p>' if meta_bits else ""

    toc_items = []
    for fname, art in chapter_filenames:
        art_title = html.escape(art.title)
        author_suffix = f" &mdash; <em>{html.escape(art.author)}</em>" if art.author else ""
        toc_items.append(f'<li><a href="{html.escape(fname)}">{art_title}</a>{author_suffix}</li>')

    toc_html = f'<ol class="issue-toc">\n{"".join(toc_items)}\n</ol>' if toc_items else ""

    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">\n'
        "<head>\n"
        f"  <title>{title_esc}</title>\n"
        '  <link rel="stylesheet" type="text/css" href="style/main.css" />\n'
        "</head>\n"
        "<body>\n"
        '<div class="title-page">\n'
        f"  <h1>{title_esc}</h1>\n"
        f"  {meta_html}\n"
        f"  {toc_html}\n"
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


def build_epub(
    document: Document,
    output_dir: Path | str,
    image_processor: ImageProcessor | None = None,
) -> Path:
    """Build a valid .epub file for a single Document and return its Path."""
    if not document.articles:
        raise ValueError(f"Cannot build EPUB for '{document.title}': document has no articles.")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    book = epub.EpubBook()
    book.set_identifier(document.id)
    book.set_title(document.title)
    book.set_language("en")
    if document.author:
        book.add_author(document.author)
    if document.date:
        book.add_metadata("DC", "date", document.date)
    if document.description:
        book.add_metadata("DC", "description", document.description)

    css_item = epub.EpubItem(
        uid="style_main",
        file_name="style/main.css",
        media_type="text/css",
        content=EPUB_CSS.encode("utf-8"),
    )
    book.add_item(css_item)

    owns_processor = image_processor is None
    processor = image_processor or ImageProcessor()
    processor.reset_for_document()

    embedded_images: dict[str, ProcessedImage] = {}
    chapters: list[epub.EpubHtml] = []
    chapter_meta: list[tuple[str, Article]] = []

    try:
        for idx, article in enumerate(document.articles, start=1):
            base_url = article.url or document.url or ""
            rewritten_html, article_images = processor.rewrite_html_images(
                article.html_content,
                base_url=base_url,
            )
            for img in article_images:
                embedded_images[img.epub_path] = img

            clean_html = sanitize_html_fragment(rewritten_html)
            file_name = f"chapter_{idx:03d}.xhtml"
            chapter_date = document.date if len(document.articles) == 1 else ""
            xhtml = _render_chapter_xhtml(article, clean_html, date=chapter_date)

            chapter = epub.EpubHtml(
                title=article.title or f"Chapter {idx}",
                file_name=file_name,
                lang="en",
            )
            chapter.set_content(xhtml.encode("utf-8"))
            chapter.add_item(css_item)
            book.add_item(chapter)
            chapters.append(chapter)
            chapter_meta.append((file_name, article))
    finally:
        if owns_processor:
            processor.close()

    for img_idx, processed in enumerate(embedded_images.values(), start=1):
        img_item = epub.EpubItem(
            uid=f"img_{img_idx:04d}",
            file_name=processed.epub_path,
            media_type=processed.media_type,
            content=processed.data,
        )
        book.add_item(img_item)

    spine: list[object] = []
    toc: list[object] = []

    if len(chapters) > 1:
        title_page = epub.EpubHtml(
            title=document.title,
            file_name="title.xhtml",
            lang="en",
        )
        title_page.set_content(_render_title_page_xhtml(document, chapter_meta).encode("utf-8"))
        title_page.add_item(css_item)
        book.add_item(title_page)
        spine.append(title_page)
        toc.append(epub.Link("title.xhtml", document.title, "title_page"))

    spine.append("nav")
    for ch in chapters:
        spine.append(ch)
        toc.append(ch)

    book.toc = tuple(toc)
    book.add_item(epub.EpubNcx())
    nav = epub.EpubNav()
    nav.add_item(css_item)
    book.add_item(nav)
    book.spine = spine

    output_path = out_dir / sanitize_filename(document.title)
    epub.write_epub(str(output_path), book, {"raise_exceptions": True})
    size_kb = output_path.stat().st_size / 1024
    logger.info(
        "Built EPUB '%s' (%d chapter(s), %d image(s), %.1f KB)",
        output_path.name,
        len(chapters),
        len(embedded_images),
        size_kb,
    )
    return output_path
