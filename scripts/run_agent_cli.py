"""Headless end-to-end agent run on a sample gift. Usage: python -m scripts.run_agent_cli [budget]"""
import asyncio, json, sys
from backend.config import PRODUCTS
from backend.agents.orchestrator import run_agent

async def emit(ev):
    t = ev.get("type")
    if t == "tool_call":
        print(f"-> [{ev.get('agent')}] {ev['tool']} {json.dumps(ev.get('args'))[:160]}")
    elif t == "tool_result":
        print(f"   <- ok={ev.get('ok')} state={ev.get('state')} {ev.get('ms','')}ms {str(ev.get('preview'))[:160]}")
    else:
        print(f"** [{ev.get('agent')}] {ev.get('text')}")

gift = {"budget": float(sys.argv[1]) if len(sys.argv) > 1 else 100,
        "friend": {"name": "Sam", "interests": ["Toys", "Electronics"],
                   "on_mind": "I've been wanting to get back into collecting Hot Wheels"},
        "liked": [p["id"] for p in PRODUCTS if p["demo_target"]] + ["p06", "p15"],
        "passed": ["p08", "p10", "p12"]}
res = asyncio.run(run_agent(gift, PRODUCTS, emit))
print(json.dumps({"recs": [(r["name"], r["list_price"], r["final_price"], bool(r["deal"])) for r in res["recommendations"]],
                  "rejected": res["rejected"]}, indent=1))
