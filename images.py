"""Image downloading, Pillow format conversion/resizing, and HTML rewriting."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; KindleArticleScraper/0.1; +https://github.com/local/kindle-articles)"
)
DEFAULT_MAX_WIDTH = 1000
DEFAULT_JPEG_QUALITY = 80
DEFAULT_GRAYSCALE = True
PNG_MAX_BYTES_BEFORE_JPEG = 400 * 1024  # Keep crisp small charts as PNG; compress huge ones as JPEG


@dataclass(frozen=True)
class ProcessedImage:
    """A Kindle-compatible image ready to be embedded in an EPUB."""

    epub_path: str
    media_type: str
    data: bytes
    original_url: str
    width: int
    height: int


def parse_srcset_best(srcset: str) -> str | None:
    """Return the highest-resolution (or last) URL from an HTML srcset attribute."""
    best_url: str | None = None
    best_score = -1.0
    for candidate in srcset.split(","):
        parts = candidate.strip().split()
        if not parts:
            continue
        url = parts[0]
        score = 0.0
        if len(parts) > 1:
            descriptor = parts[1].lower()
            try:
                if descriptor.endswith("w"):
                    score = float(descriptor[:-1])
                elif descriptor.endswith("x"):
                    score = float(descriptor[:-1]) * 1000.0
            except ValueError:
                score = 0.0
        if best_url is None or score >= best_score:
            best_url = url
            best_score = score
    return best_url


def extract_image_url(img_tag: Tag, base_url: str) -> str | None:
    """Extract and resolve the best image URL from an <img> tag."""
    raw: str | None = None
    for attr in ("src", "data-src", "data-lazy-src", "data-original"):
        val = img_tag.get(attr)
        if isinstance(val, str):
            val = val.strip()
            if val and not val.startswith("data:"):
                raw = val
                break

    if not raw:
        srcset = img_tag.get("srcset") or img_tag.get("data-srcset")
        if isinstance(srcset, str) and srcset.strip():
            raw = parse_srcset_best(srcset)

    if not raw or raw.startswith("data:"):
        return None

    resolved = urljoin(base_url, raw)
    parsed = urlparse(resolved)
    if parsed.scheme not in ("http", "https"):
        return None
    return resolved


def convert_image_bytes(
    raw_bytes: bytes,
    max_width: int = DEFAULT_MAX_WIDTH,
    jpeg_quality: int = DEFAULT_JPEG_QUALITY,
    grayscale: bool = DEFAULT_GRAYSCALE,
) -> tuple[bytes, str, str, int, int]:
    """Convert raw image bytes to a Kindle-safe JPEG or PNG, downscaling if needed.

    Returns ``(encoded_bytes, media_type, extension, width, height)``.
    """
    with Image.open(io.BytesIO(raw_bytes)) as img:
        orig_format = (img.format or "").upper()
        # For animated GIF/WebP, use the first frame
        if getattr(img, "is_animated", False):
            img.seek(0)

        img = ImageOps.exif_transpose(img)

        # Composite transparency onto white so charts/diagrams render cleanly on e-ink
        has_alpha = img.mode in ("RGBA", "LA") or (
            img.mode == "P" and "transparency" in img.info
        )
        if has_alpha:
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[-1])
            processed_img = background
        elif img.mode != "RGB":
            processed_img = img.convert("RGB")
        else:
            processed_img = img.copy()

    if grayscale:
        processed_img = processed_img.convert("L")

    width, height = processed_img.size
    if width > max_width:
        ratio = max_width / float(width)
        new_height = max(1, int(round(height * ratio)))
        processed_img = processed_img.resize((max_width, new_height), Image.Resampling.LANCZOS)
        width, height = processed_img.size

    # Keep small PNG/GIF diagrams lossless as PNG; convert WebP/JPEG/large images to JPEG
    if orig_format in ("PNG", "GIF"):
        png_buf = io.BytesIO()
        processed_img.save(png_buf, format="PNG", optimize=True)
        png_bytes = png_buf.getvalue()
        if len(png_bytes) <= PNG_MAX_BYTES_BEFORE_JPEG:
            return png_bytes, "image/png", ".png", width, height

        jpg_buf = io.BytesIO()
        processed_img.save(jpg_buf, format="JPEG", quality=jpeg_quality, optimize=True)
        jpg_bytes = jpg_buf.getvalue()
        if len(jpg_bytes) < len(png_bytes):
            return jpg_bytes, "image/jpeg", ".jpg", width, height
        return png_bytes, "image/png", ".png", width, height

    jpg_buf = io.BytesIO()
    processed_img.save(jpg_buf, format="JPEG", quality=jpeg_quality, optimize=True)
    return jpg_buf.getvalue(), "image/jpeg", ".jpg", width, height


class ImageProcessor:
    """Downloads, converts, caches, and rewrites HTML references for EPUB images."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        max_width: int = DEFAULT_MAX_WIDTH,
        jpeg_quality: int = DEFAULT_JPEG_QUALITY,
        grayscale: bool = DEFAULT_GRAYSCALE,
        timeout: float = 20.0,
    ) -> None:
        self._owns_client = client is None
        self.client = client or httpx.Client(
            follow_redirects=True,
            timeout=timeout,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8,*/*;q=0.5",
            },
        )
        self.max_width = max_width
        self.jpeg_quality = jpeg_quality
        self.grayscale = grayscale
        self._cache: dict[str, ProcessedImage | None] = {}
        self._counter = 0

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> ImageProcessor:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def reset_for_document(self) -> None:
        """Reset image numbering and cache for a new EPUB document."""
        self._cache.clear()
        self._counter = 0

    @staticmethod
    def _fallback_urls(url: str) -> list[str]:
        """Return candidate fallback URLs (e.g. unwrapped original asset for Netlify image proxy)."""
        parsed = urlparse(url)
        fallbacks: list[str] = []
        if parsed.path.startswith("/.netlify/images"):
            qs = parse_qs(parsed.query)
            orig = qs.get("url", [])
            if orig and orig[0].startswith(("http://", "https://")):
                fallbacks.append(orig[0])
        return fallbacks

    def fetch_and_process(self, url: str) -> ProcessedImage | None:
        """Download and convert a single image URL, returning None on failure."""
        if url in self._cache:
            return self._cache[url]

        candidates = [url, *self._fallback_urls(url)]
        last_exc: Exception | None = None
        result: tuple[bytes, str, str, int, int] | None = None

        for candidate in candidates:
            try:
                response = self.client.get(candidate)
                response.raise_for_status()
                result = convert_image_bytes(
                    response.content,
                    max_width=self.max_width,
                    jpeg_quality=self.jpeg_quality,
                    grayscale=self.grayscale,
                )
                break
            except (httpx.HTTPError, UnidentifiedImageError, OSError, ValueError) as exc:
                last_exc = exc

        if result is None:
            logger.warning("Skipping broken or unsupported image %s: %s", url, last_exc)
            self._cache[url] = None
            return None

        data, media_type, ext, width, height = result
        self._counter += 1
        epub_path = f"images/img_{self._counter:04d}{ext}"
        processed = ProcessedImage(
            epub_path=epub_path,
            media_type=media_type,
            data=data,
            original_url=url,
            width=width,
            height=height,
        )
        self._cache[url] = processed
        return processed

    def rewrite_html_images(
        self,
        html_content: str,
        base_url: str,
    ) -> tuple[str, list[ProcessedImage]]:
        """Download all images in an HTML fragment and rewrite <img src> to internal EPUB paths."""
        soup = BeautifulSoup(html_content, "lxml")
        body = soup.body or soup

        # Unwrap <picture> tags and remove <source> elements (unsupported on Kindle)
        for source_tag in body.find_all("source"):
            source_tag.decompose()
        for picture_tag in body.find_all("picture"):
            picture_tag.unwrap()

        used_images: dict[str, ProcessedImage] = {}

        for img_tag in list(body.find_all("img")):
            resolved_url = extract_image_url(img_tag, base_url)
            if not resolved_url:
                logger.debug("Removing <img> without usable URL")
                img_tag.decompose()
                continue

            processed = self.fetch_and_process(resolved_url)
            if processed is None:
                # Gracefully remove broken images so Kindle doesn't show broken boxes
                img_tag.decompose()
                continue

            alt_text = img_tag.get("alt", "")
            # Strip noisy responsive/lazy attributes; keep clean EPUB-safe attributes only
            img_tag.attrs = {"src": processed.epub_path, "alt": alt_text}
            used_images[processed.epub_path] = processed

        # Remove any <figure> that became completely empty after removing broken images
        for fig in list(body.find_all("figure")):
            if not fig.find("img") and not fig.get_text(strip=True):
                fig.decompose()

        rendered = "".join(str(child) for child in body.contents)
        return rendered, list(used_images.values())
