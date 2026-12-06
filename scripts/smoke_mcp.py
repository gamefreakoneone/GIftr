"""Live MCP sanity check (hackathon hard gate). Usage: python -m scripts.smoke_mcp [--schemas]"""
import asyncio
import json
import sys

from backend.mcp_client import AxiomsMCP


async def main():
    async with AxiomsMCP() as mcp:
        if "--schemas" in sys.argv:
            for server in ("truth", "deals"):
                print(f"\n===== {server} =====")
                for t in await mcp.list_tools(server):
                    print(json.dumps(t, indent=1)[:3000])
            return
        r = await mcp.call("axioms_consult", {"category": "headphones", "question": "What matters when buying headphones as a gift?"})
        print("axioms_consult:", r["ok"], r["state"], json.dumps(r["data"])[:800])
        for d in ("walmart.com", "creations.mattel.com"):
            r = await mcp.call("get_merchant_verification", {"merchant": d})
            print(f"get_merchant_verification {d}:", r["ok"], r["state"], json.dumps(r["data"])[:800])


asyncio.run(main())
