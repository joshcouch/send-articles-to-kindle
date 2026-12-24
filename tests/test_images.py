"""Unit tests for image downloading, Pillow conversion/resizing, and HTML rewriting."""

from __future__ import annotations

import io

import httpx
from bs4 import BeautifulSoup
from PIL import Image

from images import ImageProcessor, convert_image_bytes, extract_image_url


def _make_image_bytes(
    width: int,
    height: int,
    fmt: str,
    mode: str = "RGB",
    color: tuple[int, ...] = (40, 120, 200),
) -> bytes:
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_convert_webp_to_jpeg_and_downscale() -> None:
    webp_bytes = _make_image_bytes(2400, 1200, "WEBP")
    out_bytes, media_type, ext, w, h = convert_image_bytes(webp_bytes)

    assert media_type == "image/jpeg"
    assert ext == ".jpg"
    assert (w, h) == (1000, 500)

    with Image.open(io.BytesIO(out_bytes)) as result:
        assert result.format == "JPEG"
        assert result.mode == "L"
        assert result.size == (1000, 500)


def test_convert_transparent_png_keeps_crisp_small_png() -> None:
    png_bytes = _make_image_bytes(400, 300, "PNG", mode="RGBA", color=(10, 20, 30, 128))
    out_bytes, media_type, ext, w, h = convert_image_bytes(png_bytes)

    assert media_type == "image/png"
    assert ext == ".png"
    assert (w, h) == (400, 300)

    with Image.open(io.BytesIO(out_bytes)) as result:
        assert result.format == "PNG"
        assert result.mode == "L"  # Composited onto white and converted to grayscale for e-ink


def test_convert_color_mode_preserves_rgb() -> None:
    webp_bytes = _make_image_bytes(800, 400, "WEBP")
    out_bytes, media_type, ext, w, h = convert_image_bytes(webp_bytes, grayscale=False)

    assert media_type == "image/jpeg"
    assert ext == ".jpg"
    with Image.open(io.BytesIO(out_bytes)) as result:
        assert result.mode == "RGB"


def test_extract_image_url_handles_relative_and_lazy() -> None:
    soup = BeautifulSoup(
        '<img data-src="/.netlify/images?url=https%3A%2F%2Fassets.example.com%2Fa.png&amp;w=2000" src="data:image/gif;base64,R0lGOD"/>',
        "lxml",
    )
    url = extract_image_url(soup.find("img"), "https://worksinprogress.co/issue/test/")
    assert url == "https://worksinprogress.co/.netlify/images?url=https%3A%2F%2Fassets.example.com%2Fa.png&w=2000"


def test_rewrite_html_images_rewrites_paths_and_skips_broken() -> None:
    webp_bytes = _make_image_bytes(1600, 800, "WEBP")
    png_bytes = _make_image_bytes(300, 200, "PNG")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/charts/chart1.webp":
            return httpx.Response(200, content=webp_bytes, headers={"content-type": "image/webp"})
        if request.url.path == "/issue/img/diagram.png":
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        if request.url.path == "/broken.jpg":
            return httpx.Response(404)
        if request.url.path == "/corrupt.png":
            return httpx.Response(200, content=b"not-actually-an-image")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    html = """
    <p>Intro paragraph</p>
    <figure>
      <picture>
        <source srcset="/charts/chart1.webp 2x"/>
        <img src="/charts/chart1.webp" srcset="/charts/chart1.webp 1600w" loading="lazy" alt="Growth chart"/>
      </picture>
      <figcaption>Figure 1</figcaption>
    </figure>
    <p><img src="../img/diagram.png" alt="Diagram"/></p>
    <p><img src="/charts/chart1.webp" alt="Duplicate reference"/></p>
    <figure><img src="/broken.jpg" alt="Missing"/></figure>
    <p><img src="/corrupt.png" alt="Corrupt"/></p>
    """

    with httpx.Client(transport=transport) as client:
        processor = ImageProcessor(client=client, max_width=1200)
        rewritten, embedded = processor.rewrite_html_images(
            html,
            base_url="https://example.com/issue/demo/",
        )

    assert len(embedded) == 2
    assert embedded[0].epub_path == "images/img_0001.jpg"
    assert embedded[0].media_type == "image/jpeg"
    assert embedded[0].width == 1200
    assert embedded[1].epub_path == "images/img_0002.png"
    assert embedded[1].media_type == "image/png"

    soup = BeautifulSoup(rewritten, "lxml")
    assert soup.find("picture") is None
    assert soup.find("source") is None
    imgs = soup.find_all("img")
    assert len(imgs) == 3  # chart1 (used twice) + diagram; broken & corrupt removed
    assert imgs[0]["src"] == "images/img_0001.jpg"
    assert "srcset" not in imgs[0].attrs
    assert "loading" not in imgs[0].attrs
    assert imgs[1]["src"] == "images/img_0002.png"
    assert imgs[2]["src"] == "images/img_0001.jpg"  # Deduplicated from cache
    # Empty <figure> left by broken image should be removed, valid <figure> kept
    assert len(soup.find_all("figure")) == 1


def test_netlify_image_proxy_falls_back_to_original_asset_url() -> None:
    jpg_bytes = _make_image_bytes(1800, 1000, "JPEG")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.netlify/images":
            return httpx.Response(422)
        if str(request.url) == "https://assets.worksinprogress.co/chart.jpg":
            return httpx.Response(200, content=jpg_bytes, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    html = '<img src="/.netlify/images?url=https%3A%2F%2Fassets.worksinprogress.co%2Fchart.jpg&amp;w=14384"/>'
    with httpx.Client(transport=transport) as client:
        processor = ImageProcessor(client=client, max_width=1200)
        rewritten, embedded = processor.rewrite_html_images(
            html, base_url="https://worksinprogress.co/issue/test/"
        )

    assert len(embedded) == 1
    assert embedded[0].width == 1200
    assert 'src="images/img_0001.jpg"' in rewritten
