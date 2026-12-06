"""Download a product photo for each swipe card into frontend/img/<id>.jpg.

Uses Tavily image search (no MCP calls, so it doesn't touch the Axioms daily cap).
Skips items whose image already exists; pass --force to refetch, or ids to limit:
    python -m scripts.fetch_images            # all missing
    python -m scripts.fetch_images p03 p21    # just these
"""
from __future__ import annotations

import sys

import httpx
from tavily import TavilyClient

from backend.config import FRONTEND_DIR, PRODUCTS, TAVILY_API_KEY
from backend.images import HEADERS, download_first

IMG_DIR = FRONTEND_DIR / "img"


def candidates(tavily: TavilyClient, name: str) -> list[str]:
    res = tavily.search(f"{name} product photo", include_images=True, max_results=5)
    return [i if isinstance(i, str) else i.get("url", "") for i in res.get("images", [])]


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv
    tavily = TavilyClient(api_key=TAVILY_API_KEY)
    with httpx.Client(headers=HEADERS, follow_redirects=True, timeout=15) as http:
        for p in PRODUCTS:
            out = IMG_DIR / f"{p['id']}.jpg"
            if (args and p["id"] not in args) or (out.exists() and not force):
                continue
            src = download_first(candidates(tavily, p["name"]), out, http)
            print(f"{p['id']}  {'ok  ' if src else 'MISS'} {p['name']}" + (f"  <- {src}" if src else " (emoji fallback stays)"))


if __name__ == "__main__":
    main()
