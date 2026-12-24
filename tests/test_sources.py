"""Unit tests for Works in Progress and Paul Graham HTML parsers."""

from __future__ import annotations

from bs4 import BeautifulSoup

from sources.paul_graham import PaulGrahamSource
from sources.works_in_progress import WorksInProgressSource


def test_wip_extract_issue_urls_sorted_newest_first() -> None:
    html = """
    <html><body>
      <a href="/issue-24/">Issue 24</a>
      <a href="/issue-26/">Spotlight Issue 26</a>
      <a href="/issue-25/">Spotlight Issue 25</a>
      <a href="/special-issue/">Special Issue</a>
      <a href="/issue/some-article/">Article</a>
    </body></html>
    """
    urls = WorksInProgressSource.extract_issue_urls(html)
    assert urls == [
        "https://worksinprogress.co/issue-26/",
        "https://worksinprogress.co/issue-25/",
        "https://worksinprogress.co/issue-24/",
        "https://worksinprogress.co/special-issue/",
    ]


def test_wip_parse_issue_page_extracts_articles_without_nav_cruft() -> None:
    html = """
    <html><body>
      <header class="site-header">
        <a href="https://worksinprogress.co/issue/how-to-write-for-works-in-progress/">Pitch us</a>
        <a href="https://worksinprogress.co/issue/editor-role/">Jobs</a>
      </header>
      <main>
        <h1 class="issue-card__title-bar-text">Issue 26</h1>
        <article><a href="/issue/chinas-growth-machine/">China's growth machines</a></article>
        <article><a href="/issue/chinas-growth-machine/">Read now</a></article>
        <article><a href="/issue/mosquitoes-are-a-choice/">Mosquitoes are a choice</a></article>
      </main>
    </body></html>
    """
    label, urls = WorksInProgressSource.parse_issue_page(
        html, "https://worksinprogress.co/issue-26/"
    )
    assert label == "Issue 26"
    assert urls == [
        "https://worksinprogress.co/issue/chinas-growth-machine/",
        "https://worksinprogress.co/issue/mosquitoes-are-a-choice/",
    ]


def test_wip_parse_article_extracts_body_images_footnotes_and_strips_ctas() -> None:
    html = """
    <html><body>
      <header class="single-article__header-wrapper article-header article-header--featured-image">
        <div class="article-header__head-label">
          <a class="author-link" href="/our-authors/alice/">Alice</a>
          <a class="author-link" href="/our-authors/bob/">Bob</a>
        </div>
        <h1 class="article-header__head-title">Test WIP Essay</h1>
        <div class="article-header__head-date">12th October 2026</div>
        <img src="/.netlify/images?url=hero.jpg" alt="Hero"/>
      </header>
      <article class="single-article__article">
        <div class="single-article__article-content">
          <p>A claim with a citation.<sup class="article-reference" id="ref-1"><button data-jump-to="reference-item-1">1</button></sup></p>
          <figure class="wp-block-image">
            <img src="/.netlify/images?url=chart.png" alt="Manufacturing share across provinces over time."/>
          </figure>
          <a class="magazine-cta-inline" href="/print/">
            <img class="magazine-cta-inline__image" src="/promo.png"/>
            Subscribe for $100
          </a>
        </div>
      </article>
      <aside class="single-article__reference-column">
        <div class="single-article__references">
          <div class="single-article__references-item" id="reference-item-1">
            <button data-jump-to="ref-1">1</button>
            <div class="reference__text"><p>Official 2026 report.</p></div>
          </div>
        </div>
      </aside>
      <div class="single-article__article-footer-footnote">Alice and Bob are editors.</div>
    </body></html>
    """
    article, date_str = WorksInProgressSource.parse_article(
        html, "https://worksinprogress.co/issue/test/"
    )
    assert article.title == "Test WIP Essay"
    assert article.author == "Alice, Bob"
    assert date_str == "12th October 2026"
    assert "Subscribe for $100" not in article.html_content
    assert "promo.png" not in article.html_content
    assert 'href="#reference-item-1"' in article.html_content
    assert 'id="reference-item-1"' in article.html_content
    assert "Official 2026 report." in article.html_content
    assert "Alice and Bob are editors." in article.html_content
    assert "<figcaption>Manufacturing share across provinces over time.</figcaption>" in article.html_content
    assert len(article.images) == 2


def test_pg_parse_index_picks_full_essay_table() -> None:
    html = """
    <html><body>
      <table><tr><td>
        <table width="435"><tr><td>
          <a href="greatwork.html">How to Do Great Work</a>
        </td></tr></table>
        <table width="435"><tr><td>
          <a href="powerful.html">Making Startups Powerful</a><br/>
          <a href="prepare.html">How Universities Should Prepare Founders</a><br/>
          <a href="rss.html">RSS</a>
        </td></tr></table>
      </td></tr></table>
    </body></html>
    """
    essays = PaulGrahamSource.parse_index(html)
    assert essays == [
        ("https://paulgraham.com/powerful.html", "Making Startups Powerful"),
        ("https://paulgraham.com/prepare.html", "How Universities Should Prepare Founders"),
    ]


def test_pg_parse_essay_cleans_layout_and_preserves_footnotes() -> None:
    html = """
    <html><head><title>Making Startups Powerful</title></head>
    <body>
      <table><tr>
        <td><img src="https://s.turbifycdn.com/aah/paulgraham/bel-7.gif" width="69" height="357" ismap/></td>
        <td>
          <table width="435"><tr><td>
            <img src="https://s.turbifycdn.com/aah/paulgraham/title.gif" width="220" height="18" alt="Making Startups Powerful"/><br/><br/>
            <font face="verdana" size="2">September 2026<br/><br/>
            First paragraph with a note.<font color="#dddddd">[<a href="#f1n"><font color="#dddddd">1</font></a>]</font><br/><br/>
            Second paragraph with a diagram.<br/><br/>
            <img src="diagram.png" width="400" height="250" alt="Diagram"/><br/><br/>
            <b>Notes</b><br/><br/>
            [<a name="f1n"><font color="#000000">1</font></a>] This is footnote one.<br/><br/>
            </font>
          </td></tr></table>
        </td>
      </tr></table>
    </body></html>
    """
    doc = PaulGrahamSource.parse_essay(html, url="https://paulgraham.com/powerful.html")
    assert doc.title == "Paul Graham - Making Startups Powerful"
    assert doc.author == "Paul Graham"
    assert doc.date == "September 2026"
    assert len(doc.articles) == 1

    art = doc.articles[0]
    soup = BeautifulSoup(art.html_content, "lxml")

    # Decorative title GIF stripped, genuine diagram preserved
    imgs = soup.find_all("img")
    assert len(imgs) == 1
    assert imgs[0]["src"] == "diagram.png"
    assert art.images == ["https://paulgraham.com/diagram.png"]

    # No legacy <font> tags or grey colors remain
    assert soup.find("font") is None
    assert "#dddddd" not in art.html_content

    # Bidirectional footnotes preserved
    ref_sup = soup.find("sup", id="f1r")
    assert ref_sup is not None
    assert ref_sup.find("a")["href"] == "#f1n"

    target_a = soup.find("a", id="f1n")
    assert target_a is not None
    assert target_a["href"] == "#f1r"
    assert "This is footnote one." in art.html_content

    # Notes heading converted to <h2>
    h2 = soup.find("h2", id="notes")
    assert h2 is not None and h2.get_text(strip=True) == "Notes"


def test_pg_fetch_new_caps_to_latest_10_essays_while_search_sees_all() -> None:
    import httpx

    links = "".join(f'<a href="e{i}.html">Essay {i}</a><br/>' for i in range(1, 16))
    index_html = f'<html><body><table width="435"><tr><td>{links}</td></tr></table></body></html>'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/articles.html":
            return httpx.Response(200, text=index_html)
        slug = request.url.path.strip("/").removesuffix(".html")
        body = (
            f'<html><head><title>Title {slug}</title></head>'
            f'<body><table width="435"><tr><td><font>October 2026<br/><br/>Body {slug}.</font></td></tr></table></body></html>'
        )
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        src = PaulGrahamSource(client=client)
        assert src.max_recent == 10
        # Mark essays 1..8 as seen; only essays 9 and 10 should be fetched (never 11..15)
        seen = {f"https://paulgraham.com/e{i}.html" for i in range(1, 9)}
        docs = src.fetch_new(seen)
        assert [d.id for d in docs] == [
            "https://paulgraham.com/e9.html",
            "https://paulgraham.com/e10.html",
        ]
        # Older essay #15 is still discoverable via search / --include
        matches = src.search("Essay 15")
        assert matches == [("https://paulgraham.com/e15.html", "Essay 15")]
