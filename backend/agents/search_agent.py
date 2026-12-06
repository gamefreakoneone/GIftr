"""Search sub-agent: finds gift candidates on coupon-friendly (whitelisted) stores via Tavily."""
from __future__ import annotations

import asyncio
import json
import re

from tavily import TavilyClient

from ..config import AZURE_DEPLOYMENT, MERCHANTS, TAVILY_API_KEY, azure_client, today

AGENT = "Search Agent"
MAX_TURNS = 5
MAX_SEARCHES = 3

SYSTEM = """You are Giftr's Search Agent. Find concrete gift products for a friend on these coupon-friendly stores only: {domains}.
Use the tavily_search tool (at most 3 searches, short focused queries such as "Hot Wheels collector car"). Base queries on the friend's liked items, interests and what's on their mind.
Then reply with ONLY a JSON object: {{"candidates":[{{"name":..., "url":..., "merchant": <one of {domains}>, "price": <number or null>, "why": <one line>}}]}}.
Rules: max 6 candidates; url must come from a search result; price only if it literally appears in the result text, else null (never guess a price); prefer specific product pages over collection pages."""

TOOLS = [{
    "type": "function",
    "function": {
        "name": "tavily_search",
        "description": "Web search restricted to the whitelisted coupon-friendly stores.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
}]


def _merchant_for(url: str) -> str | None:
    for m in MERCHANTS:
        if m["domain"] in url:
            return m["domain"]
    return None


async def run_search_agent(brief: dict, liked: list[dict], emit, focus: str = "") -> list[dict]:
    """Returns candidates; liked catalog items are always included so the user's signals are honoured."""
    domains = [m["domain"] for m in MERCHANTS]
    tavily = TavilyClient(api_key=TAVILY_API_KEY)
    await emit({"type": "agent_start", "agent": AGENT, "text": f"Searching {', '.join(domains)} for gift ideas"})

    messages = [
        {"role": "system", "content": SYSTEM.format(domains=", ".join(domains))},
        {"role": "user", "content": json.dumps({
            "friend_interests": brief["interests"],
            "whats_on_their_mind": brief["on_mind"],
            "liked_items": [x["name"] for x in liked],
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
            tools=TOOLS, max_completion_tokens=4000, reasoning_effort="none",
        )
        msg = resp.choices[0].message
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:
            web = _parse_candidates(msg.content or "")
            break
        for tc in msg.tool_calls:
            q = json.loads(tc.function.arguments or "{}").get("query", "")
            if searches >= MAX_SEARCHES:
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": "Search limit reached. Reply now with the final JSON."})
                continue
            searches += 1
            await emit({"type": "tool_call", "kind": "web", "agent": AGENT, "server": "api.tavily.com",
                        "tool": "tavily_search", "args": {"query": q, "include_domains": domains}})
            try:
                r = await asyncio.to_thread(tavily.search, q, include_domains=domains, max_results=5)
                results = [{"title": x["title"], "url": x["url"], "content": x.get("content", "")[:400]}
                           for x in r.get("results", [])]
                await emit({"type": "tool_result", "kind": "web", "tool": "tavily_search", "ok": True,
                            "preview": "; ".join(x["title"] for x in results)[:600]})
            except Exception as e:
                results = []
                await emit({"type": "tool_result", "kind": "web", "tool": "tavily_search", "ok": False,
                            "state": "search_failed", "preview": str(e)[:300]})
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(results)})

    candidates: list[dict] = []
    for x in liked:
        candidates.append({
            "name": x["name"], "url": x["url"], "merchant": x["merchant"], "price": x["price"],
            "price_source": x.get("price_source"), "image": x.get("image"), "emoji": x.get("emoji"),
            "source": "liked_by_friend", "why": "Friend swiped right on this exact item",
        })
    for c in web:
        merchant = _merchant_for(c.get("url", "")) or c.get("merchant")
        if merchant not in domains:
            continue  # whitelist is enforced in code, not just in the prompt
        price = c.get("price") if isinstance(c.get("price"), (int, float)) else None
        candidates.append({
            "name": c.get("name", "?"), "url": c["url"], "merchant": merchant, "price": price,
            "price_source": f"Tavily search snippet · {today()}" if price else None,
            "source": "web_search", "why": c.get("why", ""),
        })
    for i, c in enumerate(candidates, 1):
        c["candidate_id"] = f"c{i}"
    await emit({"type": "agent_done", "agent": AGENT,
                "text": f"Returned {len(candidates)} candidates ({len(liked)} liked by friend, "
                        f"{len(candidates) - len(liked)} from web search)"})
    return candidates


def _parse_candidates(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(0)).get("candidates", [])
    except Exception:
        return []
