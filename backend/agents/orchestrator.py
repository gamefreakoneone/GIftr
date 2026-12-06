"""Lead agent: consults Axioms buying rules, delegates search, verifies deals, ranks, submits.

Trust rules enforced in CODE (not left to the LLM):
  * savings only from SimplyCodes-verified offers (verified, percent_off, not past ends_on)
  * final price = list price x (1 - percent_off) computed here
  * an item is accepted only if its final price <= budget and the price is known
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone

from ..config import AZURE_DEPLOYMENT, MERCHANTS, azure_client, today
from ..mcp_client import AxiomsMCP
from .search_agent import run_search_agent

AGENT = "Giftr Lead Agent"
MAX_TURNS = 14

SYSTEM = """You are Giftr's lead gift-planning agent. A gifter wants to buy a holiday gift for a friend.
You get the friend's profile (interests, what's on their mind, items they swiped right/left on) and the gifter's budget (the friend never sees it).

Work in this order, calling tools:
1. axioms_consult for at most 2 of the most relevant categories (topic e.g. "headphones", "toys", "speakers") with a question describing the gift situation (no personal names). Use the returned laws as ground rules for judging candidates.
2. run_search_agent to collect candidates from coupon-friendly stores.
3. For each merchant among the candidates: get_merchant_verification (free, cites SimplyCodes), then get_merchant_codes (verified offers). Items may be over budget only if a verified code can bring them within budget.
4. submit_recommendations, best first. Items the friend swiped right on are the strongest taste signal and have confirmed prices: include EVERY swiped-right item whose list price, or list price after the best usable verified code at its merchant, could be within budget (the system makes the final call). Then add up to 3 search-found items only if they clearly match the friend's wish. Never submit items the friend swiped left on. For each give a 2-4 sentence 'reasoning' tying the friend's swipes / interests / wish to the item AND citing at least one Axioms law id you used, plus 'fit_signals' (short tags).
Never claim a discount or price yourself: the system computes final prices from verified SimplyCodes offers. Before each tool call, write one short sentence saying what you are doing and why."""

TOOLS = [
    {"type": "function", "function": {
        "name": "axioms_consult",
        "description": "Axioms Truth Graph: research-backed buying laws for a product category.",
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "Category, e.g. headphones, toys, speakers"},
            "question": {"type": "string", "description": "Gift situation, <=500 chars, no personal data"}},
            "required": ["topic"]}}},
    {"type": "function", "function": {
        "name": "run_search_agent",
        "description": "Delegate to the Search Agent (Tavily on whitelisted coupon-friendly stores). Returns candidates with candidate_id.",
        "parameters": {"type": "object", "properties": {
            "focus": {"type": "string", "description": "Guidance for the searcher, e.g. what to look for"}}}}},
    {"type": "function", "function": {
        "name": "get_merchant_verification",
        "description": "SimplyCodes verification record for a merchant (tested/working codes, freshness). Exact domain.",
        "parameters": {"type": "object", "properties": {"merchant": {"type": "string"}}, "required": ["merchant"]}}},
    {"type": "function", "function": {
        "name": "get_merchant_codes",
        "description": "SimplyCodes verified offers at a merchant (percent_off, reveal_url, capsule). Exact domain.",
        "parameters": {"type": "object", "properties": {"merchant": {"type": "string"}}, "required": ["merchant"]}}},
    {"type": "function", "function": {
        "name": "submit_recommendations",
        "description": "Submit the final ranked picks. The system prices them with verified codes and enforces the budget.",
        "parameters": {"type": "object", "properties": {"items": {"type": "array", "items": {
            "type": "object", "properties": {
                "candidate_id": {"type": "string"},
                "reasoning": {"type": "string"},
                "fit_signals": {"type": "array", "items": {"type": "string"}}},
            "required": ["candidate_id", "reasoning"]}}}, "required": ["items"]}}},
]


class Run:
    def __init__(self, gift: dict, products: list[dict], emit):
        self.gift = gift
        self.emit = emit
        liked_ids = set(gift.get("liked", []))
        self.liked = [p for p in products if p["id"] in liked_ids]
        self.passed = [p["name"] for p in products if p["id"] in set(gift.get("passed", []))]
        self.budget = float(gift["budget"])
        self.candidates: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}         # merchant -> get_merchant_codes result
        self.verification: dict[str, dict] = {}  # merchant -> get_merchant_verification result
        self.laws: list[dict] = []
        self.result: dict | None = None
        self.gate_retry_done = False
        self.consults = 0

    # ---------- tool handlers ----------
    async def tool(self, mcp: AxiomsMCP, name: str, args: dict) -> dict:
        if name == "axioms_consult":
            self.consults += 1
            if self.consults > 2:  # daily key cap is 50 calls: keep consults lean
                return {"note": "Consult limit reached for this run; use the laws already returned."}
            r = await mcp.call("axioms_consult", {k: v for k, v in args.items() if k in ("topic", "question")},
                               agent=AGENT)
            laws = (r.get("data") or {}).get("pack", {}).get("laws", []) if r["ok"] else []
            for law in laws:
                law = {**law, "category": (r["data"].get("pack") or {}).get("category")}
                if all(l["id"] != law["id"] for l in self.laws):
                    self.laws.append(law)
            if not r["ok"]:
                return {"error": r["state"], "note": "Axioms consult unavailable; proceed on profile signals only and say so."}
            pack = r["data"].get("pack", {})
            return {"category": pack.get("category"), "laws": [{"id": l["id"], "text": l["text"][:400]} for l in laws],
                    "gates": pack.get("gates") or pack.get("elimination_gates"),
                    "consult_focus": r["data"].get("consult_focus") or pack.get("consult_focus")}

        if name == "run_search_agent":
            brief = {"interests": self.gift["friend"]["interests"], "on_mind": self.gift["friend"]["on_mind"],
                     "budget": self.budget}
            cands = await run_search_agent(brief, self.liked, self.emit, args.get("focus", ""))
            self.candidates = {c["candidate_id"]: c for c in cands}
            return {"candidates": [{k: c.get(k) for k in ("candidate_id", "name", "merchant", "price", "source", "why")}
                                   for c in cands]}

        if name in ("get_merchant_verification", "get_merchant_codes"):
            merchant = args.get("merchant", "")
            call_args = {"merchant": merchant} | ({"limit": 5} if name == "get_merchant_codes" else {})
            r = await mcp.call(name, call_args, agent=AGENT)
            (self.codes if name == "get_merchant_codes" else self.verification)[merchant] = r
            if not r["ok"]:
                return {"error": r["state"], "note": "Treat this merchant as having NO verified discount."}
            d = r["data"]
            if name == "get_merchant_verification":
                return {k: d.get(k) for k in ("verdict", "tested_count", "working_count", "working_rate",
                                              "last_verified_at", "freshness", "capsule")}
            best, _ = best_offer(r)
            return {"capsule": d.get("capsule"), "best_usable_offer": best and {
                k: best.get(k) for k in ("title", "percent_off", "storewide", "confidence", "last_verified_at")},
                "note": "Minimum-spend and eligibility rules are applied per item at submit time.",
                "offers_seen": len(d.get("offers", []))}

        if name == "submit_recommendations":
            return await self.finalize(mcp, args.get("items", []))
        return {"error": f"unknown tool {name}"}

    # ---------- deterministic pricing + budget gate ----------
    async def missed_liked(self, mcp: AxiomsMCP, picks: list[dict]) -> list[dict]:
        """Swiped-right items the agent left out that DO fit the budget once verified codes apply."""
        chosen = {p.get("candidate_id") for p in picks}
        missed = []
        for cid, c in self.candidates.items():
            if c["source"] != "liked_by_friend" or cid in chosen or c.get("price") is None:
                continue
            m = c["merchant"]
            if m not in self.codes:
                self.codes[m] = await mcp.call("get_merchant_codes", {"merchant": m, "limit": 5}, agent=AGENT)
            offer, _ = best_offer(self.codes[m], c["price"])
            final = round(c["price"] * (1 - (offer["percent_off"] if offer else 0) / 100), 2)
            if final <= self.budget:
                missed.append({"candidate_id": cid, "name": c["name"], "list_price": c["price"],
                               "final_price_with_verified_code": final,
                               "verified_offer": offer and offer.get("title")})
        return missed

    async def finalize(self, mcp: AxiomsMCP, picks: list[dict]) -> dict:
        if not self.gate_retry_done:
            self.gate_retry_done = True
            missed = await self.missed_liked(mcp, picks)
            if missed:
                names = ", ".join(f"{m['name']} (${m['list_price']:.2f} -> ${m['final_price_with_verified_code']:.2f})" for m in missed)
                await self.emit({"type": "step", "agent": "Budget & Trust Gate",
                                 "text": f"Sent back: swiped-right items that fit the budget with verified pricing were left out: {names}"})
                return {"status": "resubmit", "message": "These swiped-right items fit the budget after SimplyCodes-verified "
                        "codes. Re-submit your full list, including them, with reasoning for each.", "missed": missed}
        accepted, rejected = [], []
        for pick in picks:
            c = self.candidates.get(pick.get("candidate_id", ""))
            if not c:
                rejected.append({"candidate_id": pick.get("candidate_id"), "reason": "unknown candidate"})
                continue
            m = c["merchant"]
            if m not in self.codes:  # never price a merchant we didn't verify
                self.codes[m] = await mcp.call("get_merchant_codes", {"merchant": m, "limit": 5}, agent=AGENT)
            price = c.get("price")
            offer, offer_notes = best_offer(self.codes[m], price)
            if price is None:
                rejected.append({"name": c["name"], "reason": "no confirmed price, so it can't be checked against the budget"})
                continue
            pct = float(offer["percent_off"]) if offer else 0.0
            final = round(price * (1 - pct / 100), 2)
            if final > self.budget:
                rejected.append({"name": c["name"], "reason": f"${final:.2f} after verified savings exceeds budget ${self.budget:.2f}"})
                continue
            ver = self.verification.get(m, {})
            accepted.append({
                "name": c["name"], "url": c["url"], "merchant": m, "image": c.get("image"), "emoji": c.get("emoji"),
                "list_price": price, "final_price": final, "price_source": c.get("price_source"),
                "within_budget_only_with_code": bool(offer) and price > self.budget,
                "source": c.get("source"),
                "reasoning": pick.get("reasoning", ""), "fit_signals": pick.get("fit_signals", []),
                "laws": [l for l in self.laws if l["id"] in pick.get("reasoning", "")],
                "deal": offer and {
                    "verified": True, "verifier": "SimplyCodes", "title": offer.get("title"),
                    "percent_off": pct, "savings": round(price - final, 2),
                    "reveal_url": offer.get("reveal_url"), "code_ref": offer.get("code_ref"),
                    "code": offer.get("code"),  # only present on paid tiers
                    "confidence": offer.get("confidence"), "success_rate": offer.get("success_rate"),
                    "last_verified_at": offer.get("last_verified_at"),
                    "capsule": (self.codes[m].get("data") or {}).get("capsule"),
                },
                "merchant_record": ver.get("ok") and {k: ver["data"].get(k) for k in (
                    "tested_count", "working_count", "freshness", "last_verified_at", "capsule")},
                "no_deal_reason": None if offer else _no_deal_reason(self.codes[m]),
                "offer_notes": offer_notes,
            })
        self.result = {"generated_at": datetime.now(timezone.utc).isoformat(), "checked_on": today(),
                       "budget": self.budget, "recommendations": accepted, "rejected": rejected,
                       "laws_used": self.laws}
        await self.emit({"type": "step", "agent": "Budget & Trust Gate",
                         "text": f"Priced {len(picks)} picks with verified codes only: {len(accepted)} accepted, "
                                 f"{len(rejected)} rejected"})
        return {"accepted": len(accepted), "rejected": rejected}


MIN_CONFIDENCE = 0.5
_MIN_RE = re.compile(r"minimum(?:\s+(?:order|purchase|spend))?[^$\d]{0,12}\$\s?(\d+(?:\.\d+)?)", re.I)
_RESTRICTED = ("members only", "member only", "new customer", "first order", "second and third order",
               "pickup and delivery", "app only", "student")


def best_offer(codes_result: dict | None, price: float | None = None) -> tuple[dict | None, list[str]]:
    """Pick the best SimplyCodes-verified offer that provably applies to an item at `price`.
    Returns (offer | None, notes explaining every offer that was skipped)."""
    if not codes_result or not codes_result.get("ok"):
        return None, []
    now = today()
    usable, notes = [], []
    for o in (codes_result.get("data") or {}).get("offers", []):
        title = o.get("title") or "offer"
        low = title.lower()
        if not o.get("verified"):
            continue
        if not isinstance(o.get("percent_off"), (int, float)):
            notes.append(f"Skipped “{title}”: no fixed percentage on record, so its saving on this item can't be computed exactly")
            continue
        if o.get("storewide") is not True:
            notes.append(f"Skipped “{title}”: not confirmed storewide")
            continue
        if o.get("ends_on") and o["ends_on"][:10] < now:
            notes.append(f"Skipped “{title}”: expired {o['ends_on'][:10]}")
            continue
        if (o.get("confidence") or 0) < MIN_CONFIDENCE:
            notes.append(f"Skipped “{title}”: low verification confidence ({o.get('confidence')})")
            continue
        restricted = next((r for r in _RESTRICTED if r in low), None)
        if restricted:
            notes.append(f"Skipped “{title}”: eligibility restriction ({restricted})")
            continue
        min_spend = (o.get("minimum_spend_cents") or 0) / 100
        m = _MIN_RE.search(title)
        if m:
            min_spend = max(min_spend, float(m.group(1)))
        if price is not None and min_spend and price < min_spend:
            notes.append(f"Skipped “{title}”: needs a ${min_spend:.0f} minimum order; this item is ${price:.2f}")
            continue
        usable.append(o)
    usable.sort(key=lambda o: (o["percent_off"], o.get("confidence") or 0), reverse=True)
    return (usable[0] if usable else None), notes


def _no_deal_reason(r: dict | None) -> str:
    if not r:
        return "Not checked"
    if not r.get("ok"):
        return f"SimplyCodes: {r.get('state')} (could not verify, so no saving is claimed)"
    return "No verified code applies to this item right now (SimplyCodes), so it is shown at full price"


async def run_agent(gift: dict, products: list[dict], emit) -> dict:
    run = Run(gift, products, emit)
    friend = gift["friend"]
    await emit({"type": "agent_start", "agent": AGENT,
                "text": f"Planning gift for {friend['name']}: interests {', '.join(friend['interests']) or 'none'}, "
                        f"{len(run.liked)} right-swipes, budget ${run.budget:.0f}"})
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": json.dumps({
            "budget_usd": run.budget, "friend_interests": friend["interests"],
            "whats_on_their_mind": friend["on_mind"],
            "swiped_right": [{"name": p["name"], "category": p["category"], "merchant": p["merchant"],
                              "price": p["price"]} for p in run.liked],
            "swiped_left": run.passed,
            "coupon_friendly_merchants": [m["domain"] for m in MERCHANTS],
        })},
    ]
    client = azure_client()
    async with AxiomsMCP(emit) as mcp:
        for _ in range(MAX_TURNS):
            resp = await asyncio.to_thread(
                client.chat.completions.create, model=AZURE_DEPLOYMENT, messages=messages,
                tools=TOOLS, max_completion_tokens=8000, reasoning_effort="none")
            msg = resp.choices[0].message
            messages.append(msg.model_dump(exclude_none=True))
            if msg.content and msg.content.strip():
                await emit({"type": "agent_message", "agent": AGENT, "text": msg.content.strip()[:800]})
            if not msg.tool_calls:
                break
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                out = await run.tool(mcp, tc.function.name, args)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(out)[:12000]})
            if run.result is not None:
                break
        if run.result is None:  # model never submitted: honest fallback with liked items
            await emit({"type": "step", "agent": AGENT, "text": "Agent did not submit; falling back to liked items"})
            if not run.candidates:
                await run.tool(mcp, "run_search_agent", {})
            await run.finalize(mcp, [{"candidate_id": cid, "reasoning": "Friend swiped right on this item."}
                                     for cid, c in run.candidates.items() if c["source"] == "liked_by_friend"][:5])
    return run.result
