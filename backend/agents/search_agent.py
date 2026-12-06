"""Search sub-agent: discovers NEW products that match the friend's swipe taste, on coupon-friendly stores.

Flow: LLM plans <=3 Tavily searches from the taste profile -> picks product pages ->
code enriches each pick with a real price + photo from the store page itself
(walmart.com via Tavily extract, Shopify stores via their public product JSON).
A pick with no price on its own page stays unpriced and is later rejected honestly.
"""
from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from typing import Any
from urllib.parse import urlparse

import httpx
from tavily import TavilyClient

from ..config import AZURE_DEPLOYMENT, MERCHANTS, TAVILY_API_KEY, azure_client, today
from ..images import HEADERS, cache_found_image

AGENT = "Search Agent"
# "none" is accepted by the Azure deployment but not in the SDK's ReasoningEffort Literal.
NO_REASONING: Any = "none"
MAX_TURNS = 5
MAX_SEARCHES = 3
MAX_FINDS = 6

SYSTEM = """You are Giftr's Search Agent. The friend swiped through product cards: their right-swipes reveal their TASTE.
Your job: discover NEW products (not the ones they already swiped on) that this person would love, on these coupon-friendly stores only: {domains}.

1. Read the taste profile: which categories, brands, styles, price tiers and use-cases the right-swipes have in common, what the left-swipes rule out, plus their interests and the thing they've always wanted.
2. Use tavily_search (at most 3 searches, short concrete product queries such as "JBL Charge 6 speaker" or "Hot Wheels RLC exclusive"). Spread searches across the strongest taste signals; one search may target their wish.
3. Reply with ONLY a JSON object: {{"candidates":[{{"name":..., "url":..., "merchant": <one of {domains}>, "taste_link": <which right-swipe(s) or wish this echoes, and how>, "why": <one line>}}]}}.

Rules: max 6 candidates, at least 2 different taste signals covered; url must be a single PRODUCT page copied from a search result (walmart.com/ip/... or creations.mattel.com/products/...), never a search, category or collection page; do not return items the friend already swiped on; never state a price (the system reads it from the store page)."""

TOOLS: list[Any] = [{
    "type": "function",
    "function": {
        "name": "tavily_search",
        "description": "Web search restricted to the whitelisted coupon-friendly stores.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
}]

_PRODUCT_PATH = re.compile(r"/ip/|/products/")
_WALMART_PRICE = re.compile(r"Current price is\s*(?:USD)?\s*(?:Now\s*)?\$(\d[\d,]*\.\d\d)")
_VARIANT_PRICE = re.compile(r"^([^\n$|]{1,60}), \$(\d[\d,]*\.\d\d)", re.M)
_ACTUAL_VARIANT = re.compile(r"Actual (?:Color|Size|Style)\s*([^\n|]+)")


def _merchant_for(url: str) -> str | None:
    host = urlparse(url).netloc.lower()
    for m in MERCHANTS:
        if host == m["domain"] or host.endswith("." + m["domain"]):
            return m["domain"]
    return None


def taste_profile(liked: list[dict], passed: list[dict]) -> dict:
    cats = Counter(p["category"] for p in liked)
    prices = sorted(p["price"] for p in liked)
    return {
        "loved_categories": [c for c, _ in cats.most_common()],
        "loved_items": [f'{p["name"]} ({p["category"]})' for p in liked],
        "passed_on": [f'{p["name"]} ({p["category"]})' for p in passed],
        "liked_price_range_usd": [prices[0], prices[-1]] if prices else None,
    }


def walmart_price(raw: str) -> tuple[float | None, str]:
    m = _WALMART_PRICE.search(raw)
    if m:
        return float(m.group(1).replace(",", "")), "current price"
    variants = [(n.strip(), float(p.replace(",", ""))) for n, p in _VARIANT_PRICE.findall(raw)]
    if variants and len({p for _, p in variants}) == 1:
        return variants[0][1], "listed price"
    actual = _ACTUAL_VARIANT.search(raw)
    if actual:  # price of the variant this page is for, e.g. "White, $79.95, was $149.95"
        hit = [p for n, p in variants if n == actual.group(1).strip()]
        if hit:
            return hit[0], f"{actual.group(1).strip()} variant price"
    return None, "no single price on the page"


async def enrich(finds: list[dict], tavily: TavilyClient, emit) -> None:
    """Fill price, price_source, image, available from each find's own store page (in place)."""
    walmart = [f for f in finds if f["merchant"] == "walmart.com"]
    shopify = [f for f in finds if f["merchant"] != "walmart.com"]

    if walmart:
        urls = [f["url"] for f in walmart]
        await emit({"type": "tool_call", "kind": "web", "agent": AGENT, "server": "api.tavily.com",
                    "tool": "tavily_extract", "args": {"urls": len(urls), "purpose": "read price + photo from each product page"}})
        try:
            r = await asyncio.to_thread(tavily.extract, urls, include_images=True)
            pages = {x["url"]: x for x in r.get("results", [])}
            ok = True
        except Exception as e:
            pages, ok = {}, False
            await emit({"type": "tool_result", "kind": "web", "tool": "tavily_extract", "ok": False,
                        "state": "extract_failed", "preview": str(e)[:300]})
        for f in walmart:
            page = pages.get(f["url"])
            if not page:
                f["price_note"] = "store page could not be read"
                continue
            f["price"], f["price_note"] = walmart_price(page.get("raw_content") or "")
            f["_images"] = [i for i in page.get("images", []) if "walmartimages" in i][:4]
        if ok:
            await emit({"type": "tool_result", "kind": "web", "tool": "tavily_extract", "ok": True,
                        "preview": "; ".join(f'{f["name"][:40]}: {"$%.2f" % f["price"] if f.get("price") else "no price"}'
                                             for f in walmart)[:600]})

    async with httpx.AsyncClient(headers=HEADERS, follow_redirects=True, timeout=12) as http:
        for f in shopify:  # Shopify storefronts publish product JSON at /products/<handle>.js
            try:
                d = (await http.get(f["url"].split("?")[0].rstrip("/") + ".js")).json()
                f["price"], f["price_note"] = round(d["price"] / 100, 2), "current price"
                f["available"] = bool(d.get("available", True))
                img = d.get("featured_image") or ""
                f["_images"] = ["https:" + img if img.startswith("//") else img]
            except Exception:
                f["price_note"] = "store product JSON unavailable"

    imgs = await asyncio.gather(*(asyncio.to_thread(cache_found_image, f["url"], f.get("_images", []))
                                  for f in finds))
    for f, img in zip(finds, imgs):
        f.pop("_images", None)
        f["image"] = img
        if f.get("price") is not None:
            f["price_source"] = f'{f["merchant"]} product page ({f["price_note"]}) · {today()}'


async def run_search_agent(brief: dict, liked: list[dict], emit, focus: str = "",
                           passed: list[dict] | None = None) -> list[dict]:
    """Returns candidates: every liked catalog item plus up to 6 new taste-matched finds."""
    domains = [m["domain"] for m in MERCHANTS]
    tavily = TavilyClient(api_key=TAVILY_API_KEY)
    profile = taste_profile(liked, passed or [])
    await emit({"type": "agent_start", "agent": AGENT,
                "text": f"Reading their taste from {len(liked)} right-swipes "
                        f"({', '.join(profile['loved_categories']) or 'no categories'}) to discover new gifts on {', '.join(domains)}"})

    messages: list[Any] = [
        {"role": "system", "content": SYSTEM.format(domains=", ".join(domains))},
        {"role": "user", "content": json.dumps({
            "taste_profile": profile,
            "friend_interests": brief["interests"],
            "always_wanted": brief["on_mind"],
            "budget_usd": brief["budget"],
            "focus_from_lead_agent": focus,
        })},
    ]
    web: list[dict] = []
    searches = 0
    client = azure_client()
    for _ in range(MAX_TURNS):
        resp = await asyncio.to_thread(
            client.chat.completions.create, model=AZURE_DEPLOYMENT, messages=messages,
            tools=TOOLS, max_completion_tokens=4000, reasoning_effort=NO_REASONING,
        )
        msg = resp.choices[0].message
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:
            web = _parse_candidates(msg.content or "")
            break
        for tc in msg.tool_calls:
            if tc.type != "function":
                continue
            q = json.loads(tc.function.arguments or "{}").get("query", "")
            if searches >= MAX_SEARCHES:
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": "Search limit reached. Reply now with the final JSON."})
                continue
            searches += 1
            await emit({"type": "tool_call", "kind": "web", "agent": AGENT, "server": "api.tavily.com",
                        "tool": "tavily_search", "args": {"query": q, "include_domains": domains}})
            try:
                r = await asyncio.to_thread(tavily.search, q, include_domains=domains, max_results=6)
                results = [{"title": x["title"], "url": x["url"], "content": x.get("content", "")[:300]}
                           for x in r.get("results", [])]
                await emit({"type": "tool_result", "kind": "web", "tool": "tavily_search", "ok": True,
                            "preview": "; ".join(x["title"] for x in results)[:600]})
            except Exception as e:
                results = []
                await emit({"type": "tool_result", "kind": "web", "tool": "tavily_search", "ok": False,
                            "state": "search_failed", "preview": str(e)[:300]})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(results)})

    # Whitelist, product-page and novelty rules are enforced in code, not just in the prompt.
    seen = {x["url"] for x in liked}
    finds: list[dict] = []
    for c in web:
        url = (c.get("url") or "").strip()
        merchant = _merchant_for(url)
        if not merchant or not _PRODUCT_PATH.search(url) or url in seen:
            continue
        seen.add(url)
        finds.append({"name": c.get("name", "?"), "url": url, "merchant": merchant, "price": None,
                      "source": "web_search", "why": c.get("why", ""), "taste_link": c.get("taste_link", ""),
                      "emoji": "✨"})
        if len(finds) >= MAX_FINDS:
            break
    if finds:
        await enrich(finds, tavily, emit)

    candidates: list[dict] = [{
        "name": x["name"], "url": x["url"], "merchant": x["merchant"], "price": x["price"],
        "price_source": x.get("price_source"), "image": x.get("image"), "emoji": x.get("emoji"),
        "source": "liked_by_friend", "why": "Friend swiped right on this exact item",
        "promo_code": x.get("promo_code"),
    } for x in liked] + finds
    for i, c in enumerate(candidates, 1):
        c["candidate_id"] = f"c{i}"
    priced = sum(1 for f in finds if f.get("price") is not None)
    await emit({"type": "agent_done", "agent": AGENT,
                "text": f"Returned {len(candidates)} candidates: {len(liked)} right-swipes + {len(finds)} new taste "
                        f"matches ({priced} with a price read from the store page, "
                        f"{sum(1 for f in finds if f.get('image'))} with photos)"})
    return candidates


def _parse_candidates(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(0)).get("candidates", [])
    except Exception:
        return []
