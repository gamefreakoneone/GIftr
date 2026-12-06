"""Giftr FastAPI app: JSON API, SSE agent stream, static frontend."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import store
from .agents.orchestrator import run_agent
from .config import FRONTEND_DIR, PRODUCTS

app = FastAPI(title="Giftr")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


# ---------- pages ----------
@app.get("/")
def page_create():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/g/{gift_id}")
def page_friend(gift_id: str):
    return FileResponse(FRONTEND_DIR / "friend.html")


@app.get("/d/{gift_id}")
def page_dashboard(gift_id: str):
    return FileResponse(FRONTEND_DIR / "dashboard.html")


# ---------- helpers ----------
def _load(gift_id: str) -> dict:
    try:
        return store.load(gift_id)
    except KeyError:
        raise HTTPException(404, "Gift link not found")


def _admin(gift_id: str, k: str | None) -> dict:
    gift = _load(gift_id)
    if k != gift["admin_token"]:
        raise HTTPException(403, "Invalid dashboard key")
    return gift


# ---------- API ----------
class CreateGift(BaseModel):
    sender_name: str = Field(min_length=1, max_length=60)
    budget: float = Field(gt=0, le=100000)


@app.post("/api/gifts")
def create_gift(body: CreateGift, request: Request):
    g = store.create(body.sender_name.strip(), body.budget)
    base = str(request.base_url).rstrip("/")
    return {"id": g["id"], "share_url": f"{base}/g/{g['id']}",
            "dashboard_url": f"{base}/d/{g['id']}?k={g['admin_token']}"}


@app.get("/api/gifts/{gift_id}/public")
def public_gift(gift_id: str):
    g = _load(gift_id)
    # NOTE: budget is deliberately never included here.
    products = [{k: p[k] for k in ("id", "name", "category", "image", "emoji")} for p in PRODUCTS]
    return {"sender_name": g["sender_name"], "products": products, "status": g["status"]}


class Profile(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    interests: list[str] = []
    on_mind: str = Field(default="", max_length=500)


@app.post("/api/gifts/{gift_id}/profile")
def save_profile(gift_id: str, body: Profile):
    _load(gift_id)
    store.update(gift_id, friend=body.model_dump(), status="profiled")
    return {"ok": True}


class Swipes(BaseModel):
    liked: list[str] = []
    passed: list[str] = []


@app.post("/api/gifts/{gift_id}/swipes")
def save_swipes(gift_id: str, body: Swipes):
    _load(gift_id)
    valid = {p["id"] for p in PRODUCTS}
    store.update(gift_id, liked=[i for i in body.liked if i in valid],
                 passed=[i for i in body.passed if i in valid], status="swiped")
    return {"ok": True}


@app.get("/api/gifts/{gift_id}")
def admin_gift(gift_id: str, k: str | None = None):
    g = _admin(gift_id, k)
    by_id = {p["id"]: p for p in PRODUCTS}
    liked = [by_id[i] for i in g["liked"] if i in by_id]
    return {**{x: g[x] for x in ("id", "sender_name", "budget", "friend", "status", "result")},
            "liked_names": [p["name"] for p in liked],
            "liked_items": [{k: p[k] for k in ("name", "category", "image", "emoji")} for p in liked],
            "passed_count": len(g["passed"]),
            "has_trace": bool(g.get("trace"))}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.get("/api/gifts/{gift_id}/recommend/stream")
async def recommend_stream(gift_id: str, k: str | None = None, cached: int = 0):
    gift = _admin(gift_id, k)
    if gift["status"] not in ("swiped", "recommended") or not gift.get("friend"):
        raise HTTPException(409, "Your friend hasn't finished swiping yet")

    async def replay():
        for ev in gift.get("good_trace") or gift.get("trace", []):
            yield _sse({**ev, "replay": True})
            await asyncio.sleep(0.12)
        yield _sse({"type": "result", "result": gift.get("good_result") or gift["result"], "replay": True})

    async def live():
        queue: asyncio.Queue = asyncio.Queue()
        trace: list[dict] = []
        t0 = time.perf_counter()

        async def emit(ev: dict):
            ev = {**ev, "t": round(time.perf_counter() - t0, 2)}
            trace.append(ev)
            await queue.put(ev)

        async def worker():
            try:
                result = await run_agent(gift, PRODUCTS, emit)
                g = store.load(gift_id)
                g.update(result=result, trace=trace, status="recommended")
                capped = any(ev.get("state") == "rate_capped" for ev in trace)
                if not capped:  # keep the last clean run as the demo safety-net replay
                    g.update(good_result=result, good_trace=trace)
                store.save(g)
                await queue.put({"type": "result", "result": result})
            except Exception as e:  # surface, never hide
                await queue.put({"type": "error", "text": f"{type(e).__name__}: {e}"[:500]})
            finally:
                await queue.put(None)

        task = asyncio.create_task(worker())
        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield _sse(ev)
        finally:
            if not task.done():
                task.cancel()

    gen = replay() if cached and gift.get("result") else live()
    return StreamingResponse(gen, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
