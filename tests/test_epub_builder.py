"""Unit tests for EPUB generation, metadata, TOC, image embedding, and XHTML validity."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import httpx
from PIL import Image

from epub_builder import build_epub, sanitize_filename, sanitize_html_fragment
from images import ImageProcessor
from models import Article, Document


def _make_png(width: int = 200, height: int = 120) -> bytes:
    img = Image.new("RGB", (width, height), (20, 80, 140))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _assert_all_xml_well_formed(epub_path: Path) -> dict[str, bytes]:
    """Read every entry in the EPUB zip and verify all XML/XHTML/OPF/NCX files parse strictly."""
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(epub_path, "r") as zf:
        for name in zf.namelist():
            data = zf.read(name)
            entries[name] = data
            if name.endswith((".xhtml", ".ncx", ".opf", ".xml")):
                ET.fromstring(data)
    return entries


def test_sanitize_filename() -> None:
    assert sanitize_filename("Works in Progress - Issue 26") == "Works in Progress - Issue 26.epub"
    assert (
        sanitize_filename('Paul Graham - How to Do: Great / Work? "Now"')
        == "Paul Graham - How to Do Great Work Now.epub"
    )


def test_sanitize_html_fragment_strips_scripts_and_font_tags() -> None:
    dirty = (
        '<p><font color="#dddddd">Hello <a name="f1n" onclick="bad()">1</a></font></p>'
        "<script>alert(1)</script><iframe src='x'></iframe>"
    )
    clean = sanitize_html_fragment(dirty)
    assert "script" not in clean
    assert "iframe" not in clean
    assert "<font" not in clean
    assert "onclick" not in clean
    assert 'id="f1n"' in clean


def test_build_single_article_epub_with_images_and_footnotes(tmp_path: Path) -> None:
    png_data = _make_png(500, 300)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=png_data, headers={"content-type": "image/png"})
    )

    doc = Document(
        id="https://paulgraham.com/sample.html",
        title="Paul Graham - Sample Essay",
        author="Paul Graham",
        date="September 2026",
        source="paul_graham",
        url="https://paulgraham.com/sample.html",
        articles=[
            Article(
                title="Sample Essay",
                author="Paul Graham",
                url="https://paulgraham.com/sample.html",
                html_content=(
                    '<p>Body text with a note.<sup class="footnote-ref" id="f1r">'
                    '<a href="#f1n">[1]</a></sup></p>'
                    '<figure><img src="chart.png" alt="Chart"/><figcaption>Chart caption</figcaption></figure>'
                    '<hr/><h2 id="notes">Notes</h2>'
                    '<p><a id="f1n" href="#f1r">[1]</a> Footnote content.</p>'
                ),
            )
        ],
    )

    with httpx.Client(transport=transport) as client:
        processor = ImageProcessor(client=client)
        epub_path = build_epub(doc, output_dir=tmp_path, image_processor=processor)

    assert epub_path.exists()
    assert epub_path.name == "Paul Graham - Sample Essay.epub"

    entries = _assert_all_xml_well_formed(epub_path)
    names = set(entries.keys())
    assert "EPUB/chapter_001.xhtml" in names
    assert "EPUB/style/main.css" in names
    assert "EPUB/toc.ncx" in names
    assert "EPUB/nav.xhtml" in names
    assert "EPUB/images/img_0001.png" in names

    chapter_text = entries["EPUB/chapter_001.xhtml"].decode("utf-8")
    assert 'src="images/img_0001.png"' in chapter_text
    assert 'href="#f1n"' in chapter_text
    assert 'id="f1n"' in chapter_text
    assert "Paul Graham" in chapter_text

    opf_text = entries["EPUB/content.opf"].decode("utf-8")
    assert "Paul Graham - Sample Essay" in opf_text
    assert "September 2026" in opf_text


def test_build_multi_article_issue_epub(tmp_path: Path) -> None:
    doc = Document(
        id="https://worksinprogress.co/issue-26/",
        title="Works in Progress - Issue 26",
        author="Works in Progress",
        date="12th October 2026",
        source="works_in_progress",
        url="https://worksinprogress.co/issue-26/",
        articles=[
            Article(
                title="First Article",
                author="Alice Smith",
                html_content="<!-- editorial comment --><p>One.</p>",
            ),
            Article(title="Second Article", author="Bob Jones", html_content="<p>Two.</p>"),
        ],
    )

    epub_path = build_epub(doc, output_dir=tmp_path)
    assert epub_path.name == "Works in Progress - Issue 26.epub"

    entries = _assert_all_xml_well_formed(epub_path)
    assert "EPUB/title.xhtml" in entries
    assert "EPUB/chapter_001.xhtml" in entries
    assert "EPUB/chapter_002.xhtml" in entries

    ncx_text = entries["EPUB/toc.ncx"].decode("utf-8")
    nav_text = entries["EPUB/nav.xhtml"].decode("utf-8")
    assert "First Article" in ncx_text and "Second Article" in ncx_text
    assert "First Article" in nav_text and "Second Article" in nav_text
