# AGENTS.md — Giftr

> Tinder for gifting. Read this before touching the code.

## 1. Hackathon context (source: `Hackathon Rules/*.jpg`)

**Event:** Holiday Shopping MCP Hackathon (Axioms.ai × Product.ai × SimplyCodes), Sun Dec 6 2026.
**Code freeze 4:00 PM** (submit demo link to queue) · Demos 4:15 PM (2.5 min live + 1.5 min Q&A) · Awards 5:45 PM.

**HARD GATE:** the demo must show **at least one live, working call** to
`https://mcp.axioms.ai/mcp/deals` or `https://mcp.axioms.ai/mcp`, visible on screen.

**House rule: no hallucinated savings.**

### Scoring (100 pts)
| Criterion | Pts | What it means for Giftr |
|---|---|---|
| Real Holiday Shopper Utility | 30 | Solve "what do I buy someone I don't know well enough?" |
| Live MCP & Technical Craft | 30 | Live MCP calls, visible in the agent trace. One call passes the gate; more calls score craft |
| Trust, Honesty & Evidence | 25 | Proof capsules, verified badges, "SimplyCodes · date" citations, honest fallbacks |
| Polish & Demo Clarity | 15 | Payoff lands fast in 2.5 min |

Bonus: live proof on screen, honest about unknowns (`verify_promo_code`), real December pain, clean demo, win the room.
Track: **Gift‑List Workbench** (facts, live price, verified codes).

### MCP servers (one key, two servers, `Authorization: Bearer $AXIOMS_API_KEY`)
| Server | Tools |
|---|---|
| `https://mcp.axioms.ai/mcp` (Truth) | `axioms_consult` (category buying rules), `axioms_ground` (grounded facts), `axioms_check` |
| `https://mcp.axioms.ai/mcp/deals` (SimplyCodes) | `get_merchant_codes`, `verify_promo_code`, `get_merchant_verification`, `axioms_resolve_checkout`, `report_code_outcome` |

### Five rules (READ BEFORE YOU CODE)
1. Connect both servers with the same Bearer key, using full `https://` URLs.
2. **Deals are reveal‑only on Event keys.** You get verified rates, proof capsules and `reveal_url`. Raw coupon strings are paid‑tier only. `verify_promo_code` counts toward the **daily promo cap**.
3. `axioms_consult` is for fast category rules: pass `question` for context‑aware answers. `/mcp` is **not** a SKU catalog or price feed. Get prices from web search or store‑page JSON‑LD.
4. Use the exact storefront domain (`walmart.com`) or the full brand name. Never guess domains. **No JSON‑RPC batches** (they return HTTP 400).
5. Scan stores with `get_merchant_verification`. It doesn't count toward the promo cap.

### Error states: render them honestly, never crash
| Code | Meaning | Action |
|---|---|---|
| `developer_access_required` | OAuth without dev access | Use the Event key |
| `merchant_not_found` | Domain didn't match | Retry with the exact domain or full brand name |
| `rate_capped` | Daily/promo cap hit (resets 4 PM PT) | Show "couldn't verify" and save promo calls for the demo |
| `rate_limited` | Burst throttle (HTTP 200 + `retry_after`) | Wait `retry_after` seconds, retry |

**Cite the verifier:** name SimplyCodes and keep the date with every saving.
Docs: developers.axioms.ai (`/llms-full.txt`).

## 2. Product flow

1. **Gifter** (`/`) enters their name and a budget. They get a **share link** `/g/{id}` and a private **dashboard link** `/d/{id}?k={admin_token}`.
2. **Friend** (`/g/{id}`) sees "{Name} wants to get you something special this season…". They enter their name, pick interest bubbles (**Electronics, Toys, Skincare, Home & Kitchen, Fashion & Accessories, Sports, Luggage, Books**) and answer "What's something you've always wanted but never quite pulled the trigger on?" (stored as `on_mind`). Then they swipe through a 20‑card deck (name + photo only): picked categories first, filled from the rest. Finally they see a thank‑you screen.
   - **The budget is never sent to the friend's browser.**
3. **Gifter dashboard** shows the friend's status. Clicking **See recommendations** streams the agent trace live (SSE), then shows result cards. Each card has a name, price (slashed when a verified code applies), "Verified by SimplyCodes · date", a Reveal code button (`reveal_url`), the product link, and a collapsible **Why this?** with the agent's reasoning.

## 3. Architecture

```
frontend/ (vanilla HTML/JS/CSS, served by FastAPI)
backend/
  app.py            FastAPI routes + SSE
  config.py         .env loading (key names are stripped: `deployment ` has a trailing space)
  store.py          JSON file storage: data/gifts/<id>.json
  mcp_client.py     MCP streamable-HTTP client; one call at a time; honest error states
  agents/
    orchestrator.py Main agent (Azure OpenAI tool calling)
    search_agent.py Search sub-agent (Tavily, merchant whitelist)
data/products.json  32 hardcoded swipe items, 2+ per category (5 demo targets with demo_target=true)
frontend/img/       product photos <id>.jpg (python -m scripts.fetch_images; emoji fallback if missing)
config/merchants.json  Coupon-friendly whitelist (Walmart: all categories, Mattel Creations: Toys)
```

**Agent pipeline:**
1. Main agent calls `axioms_consult` to get the ground rules for gift buying in the friend's categories.
2. Main agent calls `run_search_agent`. The search sub‑agent queries Tavily (whitelisted domains only) using the liked items, interests, "what's on your mind" and the budget. Liked catalog items are always included as candidates. The search agent reads a **taste profile** from the swipes and finds **new** products (product pages only); code then reads each find's price and photo from its own store page (walmart.com: Tavily extract "Current price"; Shopify stores like Mattel Creations: `/products/<handle>.js`, which also gives sold-out status). Unpriced or sold-out finds are rejected honestly. The final list is a mix of swipes and 2–3 new finds; the gate sends the agent back once if it left out fitting swipes or every new find. An item may be over budget **if** its verified post‑coupon price fits.
3. Main agent ranks the candidates, then calls `get_merchant_verification`, then `get_merchant_codes`, then `verify_promo_code` (sparingly) for each merchant.
4. **Final price math happens in Python, never in the LLM.** Candidates over budget after a verified discount are dropped. Then the agent calls `submit_recommendations`.

LLM: Azure OpenAI (`openai.AzureOpenAI`, `api_version="2024-12-01-preview"`), deployment from `.env`.

## 4. Conventions

- Python env: **conda `Giftr`** (Python 3.12). Deps are in `requirements.txt`.
- Storage is **JSON files only**. No database.
- Secrets live only in `.env` (gitignored). Never hardcode or commit keys.
- **Never invent a saving or a code.** If nothing is verified, show "No verified code found — full price".
- Every price shows its source and date. Every saving shows "SimplyCodes · {date}".
- Emit a trace event for every agent step and MCP call (the trace is part of the demo).
- Save promo‑cap calls: cache MCP results per merchant in a run, and use `?cached=1` replay as a demo safety net.

## 5. Gotchas learned on the day (verified live, Dec 6)

- **Key daily cap is 50 calls across both servers** (`rate_capped`, `limit: key_daily_calls`, resets 00:00 UTC = **4:00 PM PT**). One agent run uses about 6–9 MCP calls. Develop with `GIFTR_MCP_MODE=replay` in `.env` (serves responses recorded in `data/cache/mcp_cache.json`). In `live` mode a capped/unreachable call falls back to the recorded response, and the trace shows the failure **and** labels the fallback.
- **MCP SDK is 2.x**: `streamable_http_client(url, http_client=create_mcp_http_client(headers=...))`, snake_case result fields. `axioms_consult` returns fields beyond its declared outputSchema, so `LenientSession` skips strict client validation.
- **Azure `gpt-6-luna`**: chat-completions tool calls require `reasoning_effort="none"`.
- **Free tier is reveal-only**: offers have `percent_off`/`amount_off`, `reveal_url`, `code_ref`, `confidence`, `success_rate`, `attempts`, and no literal code. Literal codes we already know are attached to catalog items as `promo_code` (e.g. p02 Datsun → `DATSUN10OFF`) and checked at pricing time with `verify_promo_code` (once per code per run; counts toward the promo cap). Its saving applies only if the verdict is `VERIFIED_OK` **and** `success_rate` ≥ 0.6 (`MIN_SUCCESS_RATE`); otherwise the card shows full price and the note says why.
- **Offer applicability is enforced in `best_offer()`**: verified, storewide, not expired, confidence ≥ 0.5, checkout success rate ≥ 60%, no eligibility restrictions (members only, new customer…), minimum spend met (parsed from `minimum_spend_cents` or the title). Example: Walmart's "10% Off Storewide (minimum Order $100)" is correctly refused for a $79.99 item.
- Confirmed domains: `walmart.com`, `creations.mattel.com` (Mattel Creations has a verified 10% storewide code).
- Demo catalog prices are labelled "Giftr demo catalog (list price snapshot)". Demo budget is **$100**: Barbie $110 → $99 with the verified Mattel storewide code; Hot Wheels Elite 64 Pandem Datsun 280ZX $22 → $12 with `DATSUN10OFF` (verify_promo_code: VERIFIED_OK, 69% over 45 tests on Dec 6); JBL / Beats / Garage are within budget at full price (Walmart's code doesn't apply under $100).
- uvicorn `--reload` on Windows can wedge during an open SSE stream: restart the server cleanly.

## 6. Run

```bash
conda activate Giftr
pip install -r requirements.txt
uvicorn backend.app:app --reload --port 8000
python -m scripts.smoke_mcp      # live MCP sanity check (uses ~3 of the 50 daily calls)
python -m scripts.run_agent_cli 100   # headless full agent run
```

## 7. Demo script (2.5 min)
1. Pain (15s): "You want to get a great gift for someone, but you don't know what they're into right now."
2. Gifter sets a $ budget → copies the link (15s).
3. Friend: profile + swipes (40s, the 5 demo items get liked).
4. Gifter: See recommendations → live trace with `axioms_consult` and the SimplyCodes calls on screen (45s).
5. Payoff: cards with slashed prices, verified badges, Why this? (30s).
