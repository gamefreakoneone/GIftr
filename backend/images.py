"""Product photo helpers shared by the search agent and scripts/fetch_images.py."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

import httpx
from PIL import Image

from .config import FRONTEND_DIR

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}
MIN_BYTES = 8_000  # skip icons / placeholders
MAX_SIDE = 900
FOUND_DIR = FRONTEND_DIR / "img" / "found"


def save_jpeg(data: bytes, out: Path) -> None:
    """Normalise to a real JPEG (white behind transparency), at most MAX_SIDE px."""
    im = Image.open(io.BytesIO(data)).convert("RGBA")
    bg = Image.new("RGB", im.size, "white")
    bg.paste(im, mask=im.split()[3])
    bg.thumbnail((MAX_SIDE, MAX_SIDE))
    out.parent.mkdir(parents=True, exist_ok=True)
    bg.save(out, "JPEG", quality=85, optimize=True)


def download_first(urls: list[str], out: Path, http: httpx.Client | None = None) -> str | None:
    """Save the first URL that is a real image to `out`; returns the source URL or None."""
    own = http is None
    http = http or httpx.Client(headers=HEADERS, follow_redirects=True, timeout=12)
    try:
        for url in urls:
            if not url or url.lower().split("?")[0].endswith((".svg", ".gif")):
                continue
            try:
                r = http.get(url)
            except httpx.HTTPError:
                continue
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") \
                    and len(r.content) >= MIN_BYTES:
                try:
                    save_jpeg(r.content, out)
                    return url
                except OSError:
                    continue
        return None
    finally:
        if own:
            http.close()


def cache_found_image(product_url: str, image_urls: list[str]) -> str | None:
    """Download a search-found product's photo once; returns its /static path."""
    name = hashlib.sha1(product_url.encode()).hexdigest()[:12] + ".jpg"
    out = FOUND_DIR / name
    if out.exists() or download_first(image_urls, out):
        return f"/static/img/found/{name}"
    return None
