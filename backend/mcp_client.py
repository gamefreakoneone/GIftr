"""MCP client for the Axioms Truth (/mcp) and SimplyCodes Deals (/mcp/deals) servers.

Rules honoured here (see AGENTS.md):
  * one JSON-RPC request at a time (no batches)
  * rate_limited -> wait retry_after and retry once
  * merchant_not_found / rate_capped / developer_access_required -> returned as honest states
  * results cached per (tool, args) within a run to protect the daily promo cap
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import AsyncExitStack
from typing import Any, Awaitable, Callable

from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from .config import AXIOMS_API_KEY, DATA_DIR, ENV, MCP_DEALS_URL, MCP_TRUTH_URL

# Daily key cap is 50 calls. Modes (env GIFTR_MCP_MODE):
#   live   (default) - real calls; successes are recorded to disk; if a live call is
#                      rate_capped/unreachable, a recorded response is used AND labelled as such.
#   replay           - serve recorded responses when available (dev mode: saves the cap).
MCP_MODE = (ENV.get("GIFTR_MCP_MODE") or "live").lower()
DISK_CACHE = DATA_DIR / "cache" / "mcp_cache.json"


def _disk_load() -> dict:
    try:
        return json.loads(DISK_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _disk_save(key: str, out: dict) -> None:
    DISK_CACHE.parent.mkdir(parents=True, exist_ok=True)
    d = _disk_load()
    d[key] = {"out": out, "recorded_at": time.strftime("%Y-%m-%d %H:%M")}
    DISK_CACHE.write_text(json.dumps(d), encoding="utf-8")

SERVERS = {"truth": MCP_TRUTH_URL, "deals": MCP_DEALS_URL}
TOOL_SERVER = {
    "axioms_consult": "truth",
    "axioms_ground": "truth",
    "axioms_check": "truth",
    "get_merchant_codes": "deals",
    "verify_promo_code": "deals",
    "get_merchant_verification": "deals",
    "axioms_resolve_checkout": "deals",
    "report_code_outcome": "deals",
}
HONEST_STATES = ("merchant_not_found", "rate_capped", "rate_limited", "developer_access_required")

Emit = Callable[[dict], Awaitable[None]]


class LenientSession(ClientSession):
    """The Axioms server adds fields beyond its declared outputSchema (e.g. axioms_consult's
    `provenance`); the strict SDK check would turn real data into an error, so skip it."""

    async def validate_tool_result(self, name, result) -> None:  # noqa: D401
        return None


async def _noop(_: dict) -> None:
    return None


def _attr(obj, *names):
    for n in names:
        try:
            v = getattr(obj, n)
        except AttributeError:
            continue
        return v
    return None


def _parse_result(res) -> Any:
    """Turn an MCP CallToolResult into plain python data."""
    sc = _attr(res, "structured_content", "structuredContent")
    if sc:
        return sc
    texts = [c.text for c in (res.content or []) if getattr(c, "type", "") == "text"]
    joined = "\n".join(texts)
    try:
        return json.loads(joined)
    except Exception:
        return {"text": joined}


def detect_state(data: Any) -> str | None:
    blob = json.dumps(data)[:4000].lower() if not isinstance(data, str) else data.lower()
    for s in HONEST_STATES:
        if s in blob:
            return s
    return None


class AxiomsMCP:
    """Holds one open session per server for the life of an agent run."""

    def __init__(self, emit: Emit = _noop):
        self.emit = emit
        self._stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._cache: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        return self

    async def __aexit__(self, *exc):
        try:
            await self._stack.__aexit__(*exc)
        except Exception:
            pass

    async def _session(self, server: str) -> ClientSession:
        if server not in self._sessions:
            headers = {"Authorization": f"Bearer {AXIOMS_API_KEY}"}
            http = await self._stack.enter_async_context(create_mcp_http_client(headers=headers))
            streams = await self._stack.enter_async_context(
                streamable_http_client(SERVERS[server], http_client=http)
            )
            read, write = streams[0], streams[1]
            session = await self._stack.enter_async_context(LenientSession(read, write))
            await session.initialize()
            self._sessions[server] = session
        return self._sessions[server]

    async def list_tools(self, server: str) -> list[dict]:
        s = await self._session(server)
        tools = await s.list_tools()
        return [
            {"name": t.name, "description": t.description, "input_schema": _attr(t, "input_schema", "inputSchema")}
            for t in tools.tools
        ]

    async def call(self, tool: str, args: dict, *, agent: str = "Giftr Agent") -> dict:
        """Call a tool. Always returns {ok, state, data, server, tool, ms, cached}."""
        server = TOOL_SERVER.get(tool, "deals")
        key = f"{tool}:{json.dumps(args, sort_keys=True)}"
        url = SERVERS[server]
        await self.emit({"type": "tool_call", "kind": "mcp", "agent": agent, "server": url,
                         "tool": tool, "args": _redact(args)})
        if key in self._cache:
            out = {**self._cache[key], "cached": True}
            await self.emit({"type": "tool_result", "kind": "mcp", "tool": tool, "server": url, **_summ(out)})
            return out
        recorded = _disk_load().get(key)
        if MCP_MODE == "replay" and recorded:
            out = {**recorded["out"], "cached": f"recorded {recorded['recorded_at']}"}
            self._cache[key] = out
            await self.emit({"type": "tool_result", "kind": "mcp", "tool": tool, "server": url, **_summ(out)})
            return out

        t0 = time.perf_counter()
        out: dict
        async with self._lock:  # strictly one request at a time
            for attempt in range(2):
                try:
                    s = await self._session(server)
                    res = await s.call_tool(tool, args)
                    data = _parse_result(res)
                    is_err = bool(_attr(res, "is_error", "isError")) or (isinstance(data, dict) and "error" in data)
                    state = (detect_state(data) or "error") if is_err else None
                    if state == "rate_limited" and attempt == 0:
                        wait = _retry_after(data)
                        await self.emit({"type": "step", "agent": agent,
                                         "text": f"SimplyCodes rate_limited; waiting {wait}s then retrying"})
                        await asyncio.sleep(wait)
                        continue
                    out = {"ok": state is None, "state": state, "data": data}
                    break
                except Exception as e:  # network / protocol errors are honest states too
                    out = {"ok": False, "state": "unreachable", "data": {"error": str(e)[:500]}}
                    break
        out.update(server=url, tool=tool, ms=int((time.perf_counter() - t0) * 1000), cached=False)
        if out["ok"]:
            self._cache[key] = out
            _disk_save(key, out)
        elif out["state"] in ("rate_capped", "unreachable") and recorded:
            # Honest fallback: show the live failure, then the recorded answer, clearly labelled.
            await self.emit({"type": "tool_result", "kind": "mcp", "tool": tool, "server": url, **_summ(out)})
            out = {**recorded["out"], "cached": f"fallback: live call {out['state']}, using response recorded {recorded['recorded_at']}"}
            self._cache[key] = out
        await self.emit({"type": "tool_result", "kind": "mcp", "tool": tool, "server": url, **_summ(out)})
        return out


def _redact(args: dict) -> dict:
    """Literal promo codes never reach the trace/UI: the gifter gets them via SimplyCodes' reveal_url."""
    return {k: ("hidden · revealed via SimplyCodes" if k == "promo_code" else v) for k, v in args.items()}


def _retry_after(data: Any) -> int:
    try:
        return max(1, min(int(data.get("retry_after", 3)), 15))
    except Exception:
        return 3


def _summ(out: dict) -> dict:
    """Trimmed payload for the UI trace."""
    raw = json.dumps(out.get("data"), ensure_ascii=False)
    return {"ok": out["ok"], "state": out.get("state"), "ms": out.get("ms"),
            "cached": out.get("cached", False), "preview": raw[:1200]}
